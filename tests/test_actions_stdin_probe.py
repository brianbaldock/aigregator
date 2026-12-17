"""Offline: keep the real prompt, ask(), trace parser and batch checks; replace only the CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'scripts' / 'actions_stdin_probe.py'
MARKER = 'PRIVATE-CLI-CANARY'

# This executable runs in the production throwaway HOME. It must derive its reply from stdin.
CLI = r'''
import json, os, sys
from pathlib import Path
root = Path(__file__).parent
with (root / 'calls').open('a') as out:
    print('call', file=out)
args = sys.argv[1:]
assert args[args.index('--model')+1] == 'gpt-6-sol'
assert args[args.index('--output-format')+1] == 'json'
assert '--available-tools=__no_tools__' in args and '--disable-builtin-mcps' in args
assert os.getcwd() == os.environ['HOME'] and not list(Path.cwd().iterdir())
assert not {'GH_TOKEN', 'KAGI_API_TOKEN_V1', 'GITHUB_ENV'} & os.environ.keys()
marker = os.environ['GITHUB_TOKEN']
print(marker, file=sys.stderr)
brief, payload = sys.stdin.read().split('\nDATA:\n')
assert brief.startswith('BATCH ONLY') and not any('DATA:' in arg for arg in args)
rows = json.loads(payload)
assert len(rows) == 3 and all(row['tier']=='news' for row in rows)
ids = [r['id'] for r in rows]
assert len(set(ids)) == 3 and all(k.isdecimal() and k not in ' '.join(args) for k in ids)
assert 'Required IDs: '+json.dumps(ids) in brief
(root / 'ids').write_text(json.dumps(ids))
d = {r['id']:dict(title=r['title'], summary=marker, themes=['models'], section='models') for r in rows}
answer = {'decisions':d}
model = 'gpt-6-sol'
info = dict(model=model,tool_count=0,tools=[])
def emit(kind, **fields):
    print(json.dumps({'type':kind,'data':fields}))
# MUTATION
emit('model.call_finished',outcome='success')
emit('session.usage_checkpoint',promptCacheBreakState=[{'models':{model:info}}])
emit('assistant.message',content=json.dumps(answer))
'''


class ProbeTests(unittest.TestCase):
    def test_workflow_is_manual_and_uses_the_production_pins(self):
        workflows = ROOT / '.github/workflows'
        path = workflows / 'daily-stdin-probe.yml'
        self.assertTrue(path.is_file(), 'missing manual workflow')
        wf = path.read_text()
        self.assertIn("'on':\n  workflow_dispatch:\npermissions: {}", wf)
        self.assertIn("github.repository == 'brianbaldock/aigregator' && github.ref == 'refs/heads/main'", wf)
        self.assertIn('persist-credentials: false', wf)
        self.assertIn('contents: read', wf)
        self.assertEqual([line.strip() for line in wf.splitlines() if ': write' in line],
                         ['copilot-requests: write'])
        self.assertEqual(wf.count('GITHUB_TOKEN: ${{ github.token }}'), 1)
        self.assertEqual(wf.count('python -B -E -S scripts/actions_stdin_probe.py'), 1)
        for banned in ('secrets.', 'environment:', 'inputs:', 'KAGI', 'pull_request', 'schedule:',
                       'actions_release', 'gather.py', 'upload-artifact', 'continue-on-error', 'git push'):
            self.assertNotIn(banned, wf)
        daily = (workflows / 'editions.yml').read_text()
        for action in ('actions/checkout@', 'actions/setup-python@'):
            pin = next(line.strip() for line in daily.splitlines() if action in line)
            self.assertIn(pin.split(' #')[0], wf)
        install = daily.split('      - name: Install verified CLI into private runner storage\n')[1]
        self.assertIn(install.split('      - name:', 1)[0], wf)

    def run_probe(self, mutation='', *, success=False, overrides=None):
        self.assertTrue(PROBE.is_file(), 'missing diagnostic entry point')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = CLI.replace('# MUTATION', mutation)
            if mutation:
                self.assertNotEqual(fixture, CLI)
            cli = root / 'copilot'
            cli.write_text(f'#!{sys.executable}\n' + fixture)
            cli.chmod(0o700)
            env = dict(HOME=tmp, RUNNER_TEMP=tmp, GITHUB_TOKEN=MARKER, GITHUB_ACTIONS='true',
                       GITHUB_REPOSITORY='brianbaldock/aigregator', GITHUB_REF='refs/heads/main',
                       GITHUB_EVENT_NAME='workflow_dispatch', KAGI_API_TOKEN_V1=MARKER, GH_TOKEN=MARKER)
            env.update(overrides or {})
            run = subprocess.run([sys.executable, '-B', '-E', '-S', str(PROBE)], cwd=tmp, env=env,
                                 capture_output=True, text=True, timeout=10)
            if overrides:
                self.assertFalse((root/'calls').exists())
                self.assertEqual((run.returncode, run.stdout, run.stderr), (1, 'FAIL gate=context\n', ''))
                return
            self.assertEqual((root/'calls').read_text().splitlines(), ['call'])
            ids = json.loads((root/'ids').read_text())
            self.assertEqual(run.stderr, '')
            for token in (MARKER, tmp, 'example.org', *ids):
                self.assertNotIn(token, run.stdout)
            self.assertEqual(run.returncode, 0 if success else 1, run.stdout)
            self.assertEqual({p.name for p in root.iterdir()}, {'copilot','calls','ids'})
            return run.stdout, ids

    def test_fresh_stdin_challenge(self):
        one, ids = self.run_probe(success=True)
        two, new_ids = self.run_probe(success=True)
        self.assertNotEqual(ids, new_ids)
        self.assertEqual(one, two)
        self.assertIn('ids=exact', one)
        self.assertIn('PASS articles=3', one)

    def test_refuse_untrusted_context_before_cli(self):
        for key, value in [('GITHUB_ACTIONS','false'), ('GITHUB_REPOSITORY','fork/aigregator'),
                           ('GITHUB_REF','refs/heads/dev'), ('GITHUB_EVENT_NAME','pull_request'),
                           ('RUNNER_TEMP','')]:
            with self.subTest(key=key):
                self.run_probe(overrides={key:value})

    def test_ids_alone_cannot_pass_without_article_evidence(self):
        for mutation in ("d[ids[0]], d[ids[1]] = d[ids[1]], d[ids[0]]",
                         "[v.update(title=' '.join(r['title'] for r in rows)) for v in d.values()]",
                         "d[ids[-1]] = {'exclude':marker}"):
            with self.subTest(mutation=mutation):
                log, _ = self.run_probe(mutation)
                self.assertIn('ids=exact', log)
                self.assertIn('FAIL gate=article-binding', log)

    def test_report_missing_input_hint_only_as_a_fixed_category(self):
        for value in ("'No editorial brief was provided on stdin. '+marker",
                      "{'code':'missing_stdin','detail':marker}"):
            with self.subTest(value=value):
                log, _ = self.run_probe("answer={'error':"+value+"}")
                self.assertEqual(log, 'error=populated refusal=absent ids=absent input_hint=missing\n'
                                      'FAIL gate=response-refused\n')

    def test_error_and_refusal_fields_never_imply_success_or_leak_content(self):
        for mutation, expected in [
            ("answer.update(error=None, refusal=False)", 'error=null refusal=false ids=exact'),
            ("answer={'error':marker}", 'error=populated refusal=absent ids=absent'),
            ("answer={'refusal':{'message':marker}}", 'error=absent refusal=populated ids=absent'),
            ("answer.update(error='',refusal=True)", 'error=empty refusal=true ids=exact'),
        ]:
            with self.subTest(expected=expected):
                log, _ = self.run_probe(mutation)
                self.assertIn(expected, log)
                self.assertIn('FAIL gate=response-refused', log)

    def test_only_allowlisted_failure_metadata(self):
        for mutation, expected in [
            ("d[marker]=d.pop(ids[0])", 'ids=mismatch'),
            ("answer={'decisions':[]}", 'ids=not-object'),
            ("answer[marker]=marker", 'gate=decision-envelope'),
            ("d[ids[1]].pop('title')", 'gate=decision-fields'),
            ("d[ids[0]]['summary']='<unsafe>'", 'gate=prose'),
            ("info['tool_count']=1", 'gate=trace-checkpoint-tools'),
            ("emit('tool.execution_start',name=marker)", 'gate=trace-tool'),
            ("emit('model.call_start',model=marker)", 'gate=trace-model'),
            ("emit('assistant.message', **{marker:marker})", 'gate=unexpected'),
            ("sys.exit(7)", 'gate=cli-exit'),
        ]:
            with self.subTest(expected=expected):
                log, _ = self.run_probe(mutation)
                self.assertIn(expected, log)
                self.assertNotIn('PASS', log)
