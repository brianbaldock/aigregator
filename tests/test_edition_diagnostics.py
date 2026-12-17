"""Run the actual Actions entry point offline. No credentials or inference."""
import datetime as dt
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MARKER = 'PRIVATE-CANARY-NEVER-LOG'


class DiagnosticTests(unittest.TestCase):
    def draft(self, rows, payload=None, *, headline=None, replacement=None, retry_code=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # Isolate the date/overwrite guard even after today's edition is live.
            shutil.copytree(ROOT / 'scripts', root / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
            folder = root / 'gather'
            folder.mkdir()
            (folder / 'digest_items.json').write_text(json.dumps(rows))
            # Local fixture on the runner boundary. No real CLI path or inherited env.
            if payload is not None:
                cli = root / 'copilot'
                messages = payload if isinstance(payload, list) else [payload]
                def emit(events):
                    return 'printf "%s\\n" ' + shlex.join([json.dumps(e) for e in events]) + '\n'
                cli.write_text('#!/bin/sh\nread -r first\ncat >/dev/null\n' +
                               'printf "%s\\n" "${first%% *}" >> "$0.calls"\n' +
                               'if [ "${first%% *}" = HEAD ]; then\n' + emit(headline or []) +
                               'elif [ -f "$0.seen" ]; then\n' + emit(replacement or messages) +
                               'else\n: > "$0.seen"\n' + emit(messages) + 'fi\n')
                cli.chmod(0o700)
            env = dict(RUNNER_TEMP=temporary, EDITION_DAY=dt.datetime.now(dt.timezone.utc).date().isoformat(),
                       KIND='daily', HOME=temporary, GITHUB_TOKEN=MARKER)
            result = subprocess.run([sys.executable, '-B', str(root/'scripts/actions_release.py'), 'draft'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=10)
            success = headline is not None
            self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
            self.assertEqual((folder/'curation.json').exists(), success)
            if success:
                result_json = json.loads((folder/'curation.json').read_bytes())
                self.assertEqual(result_json['tldr_order'], [rows[0]['url']])
            self.assertFalse((root/'candidate.md').exists())
            self.assertNotIn(MARKER, result.stdout + result.stderr)
            self.assertNotIn(temporary, result.stdout + result.stderr)
            if payload is not None:
                calls = (root / 'copilot.calls').read_text().splitlines()
                expected = ['BATCH'] * (2 if retry_code else 1) + (['HEAD'] if success else [])
                self.assertEqual(calls, expected)
            if retry_code:
                self.assertEqual(result.stdout, f'Retrying daily batch once (gate={retry_code}).\n')
            return result.stderr

    def test_public_log_distinguishes_rejections_without_echoing_inputs(self):
        url = 'https://example.org/' + MARKER
        row = dict(url=url, title=MARKER, source='Publisher', tier='news', domain='example.org',
                   credibility=3, sentiment=0, score=6, flags=[], source_count=1,
                   source_domains=['example.org'], source_urls=[dict(url=url, domain='example.org')])
        model = 'gpt-6-sol'
        info = dict(model=model, tool_count=0, tools=[])
        trace = [{'type':'model.call_finished','data':{'outcome':'success'}},
                 {'type':'session.usage_checkpoint','data':{'promptCacheBreakState':[{'models':{model:info}}]}},
                 {'type':'assistant.message','data':{'content':json.dumps({'decisions':{MARKER:{}}})}}]
        checks = [([], None, 'ledger'),
                  ([row], trace, 'decisions'),
                  ([row], trace[:-1], 'trace-message'),
                  ([row], {'type':'model.call_start','data':{'model':MARKER}}, 'trace-model'),
                  ([row], {'type':'tool.execution_start','data':{'name':MARKER}}, 'trace-tool'),
                  ([row], {'type':'model.call_finished','data':{'outcome':'success'}}, 'trace-usage'),
                  ([row], {'type':'session.start','data':{'name':MARKER}}, 'trace-finish')]
        for rows, payload, code in checks:
            with self.subTest(code=code):
                retried = 'decisions' if code == 'decisions' else None
                self.assertEqual(self.draft(rows, payload, retry_code=retried),
                                 f'Edition stage rejected (ValueError; gate={code}).\n')

        # Unexpected, data-bearing errors never get interpolated into public logs.
        broken = {'type':'assistant.message','data':{MARKER:MARKER}}
        self.assertEqual(self.draft([row], broken), 'Edition stage rejected (KeyError). See last named gate.\n')

        # Same CLI fixture and real entry point must accept a valid batch and headline.
        def reply(data):
            return trace[:-1] + [{'type':'assistant.message', 'data':{'content':json.dumps(data)}}]
        good = reply({'decisions':{'1':dict(title='Test article', summary='Test summary.',
                                            section='tools', themes=['code'])}})
        head = reply({'subtitle':'A valid test.', 'picks':[{'id':'1','blurb':'A test.'}]})
        self.assertEqual(self.draft([row], good, headline=head), '')

        def content(text):
            return trace[:-1] + [{'type':'assistant.message', 'data':{'content':text}}]

        for code, bad in [('decisions', trace), ('decision-envelope', reply({'decisions':[]})),
                          ('response-json', content('{"decisions":')), ('response-object', reply([])),
                          ('decision-type', reply({'decisions':{'1':MARKER}}))]:
            with self.subTest(recovered=code):
                self.assertEqual(self.draft([row], bad, replacement=good, headline=head, retry_code=code), '')

        # Never repair a missing safety check, even on the second attempt.
        no_usage = [good[0], good[-1]]
        self.assertEqual(self.draft([row], trace, replacement=no_usage, retry_code='decisions'),
                         'Edition stage rejected (ValueError; gate=trace-usage).\n')
        failed = [{'type':'model.call_finished', 'data':{'outcome':'failure'}}]
        for code, bad in [('duplicate-key', content('{"decisions":{},"decisions":{}}')),
                          ('response-refused', reply({'refusal':MARKER})),
                          ('response-refused', reply({'error':MARKER})),
                          ('response-object', reply(MARKER)),
                          ('prose', reply({'decisions':{'1':{'exclude':'<unsafe>'}}})),
                          ('trace-usage', no_usage), ('trace-outcome', failed)]:
            with self.subTest(immediate_stop=code):
                self.assertEqual(self.draft([row], bad), f'Edition stage rejected (ValueError; gate={code}).\n')
        self.assertEqual(self.draft([row], content('Access denied')),
                         'Edition stage rejected (JSONDecodeError). See last named gate.\n')
