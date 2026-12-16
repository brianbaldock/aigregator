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
    def draft(self, rows, payload=None, *, headline=None):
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
                               'if [ "${first%% *}" = HEAD ]; then\n' + emit(headline or []) +
                               'else\n' + emit(messages) + 'fi\n')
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
                self.assertEqual(self.draft(rows, payload), f'Edition stage rejected (ValueError; gate={code}).\n')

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
