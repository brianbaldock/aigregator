"""Public-safe diagnostics for rejected weekly model replies; no live calls."""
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
sys.path.insert(0, str(ROOT / 'scripts'))
import actions_editor
import actions_weekly


CANARY = 'PRIVATE-CANARY-https://private.example/never-log'


def answer():
    def story(ident):
        return {'ids': [ident], 'title': 'A headline', 'summary': 'A plain summary.'}
    return {'subtitle': 'A subtitle.', 'mattered': 'An opening paragraph.',
            'news': [story(f'n{i}') for i in range(1, 6)],
            'social': [story(f's{i}') for i in range(1, 4)],
            'quiet': [story('n6')], 'theme': [{'ids': ['n1'], 'text': 'A theme.'}]}


def records():
    return {f'{kind}{i}': actions_weekly.Record('2026-12-24', 'Evidence',
                                                [f'https://example.test/{kind}{i}'],
                                                'Bluesky' if kind == 's' else '')
            for kind, size in (('n', 6), ('s', 3)) for i in range(1, size + 1)}


def gate(value):
    try:
        actions_weekly._validate(value, records(), 3)
    except ValueError as exc:
        return actions_editor.public_gate(exc)
    raise AssertionError('fixture did not reject the answer')


class WeeklyDiagnosticTests(unittest.TestCase):
    def test_real_weekly_validation_errors_have_fixed_field_and_section_labels(self):
        actions_weekly._validate(answer(), records(), 3)
        for field in ('subtitle', 'mattered', 'title', 'summary', 'theme'):
            with self.subTest(field=field):
                value = answer()
                if field in ('subtitle', 'mattered'):
                    value[field] = CANARY
                elif field == 'theme':
                    value['theme'][0]['text'] = CANARY
                else:
                    value['news'][0][field] = CANARY
                self.assertEqual(gate(value), f'weekly-prose-{field}')

        value = answer()
        value['news'].pop()
        self.assertEqual(gate(value), 'weekly-count-news')
        value = answer()
        value['quiet'][0]['ids'] = ['n1']
        self.assertEqual(gate(value), 'weekly-duplicate-quiet')
        value = answer()
        value['theme'][0]['ids'] = ['n6']
        self.assertEqual(gate(value), 'weekly-theme-evidence')

    def test_labels_are_allowlisted_and_never_interpolate_exception_text(self):
        for message in ('invalid weekly prose: ' + CANARY,
                        'invalid weekly fields: ' + CANARY,
                        'invalid weekly count: ' + CANARY,
                        'invalid weekly evidence: ' + CANARY,
                        'duplicate or wrong-section evidence: ' + CANARY,
                        CANARY):
            with self.subTest(message=message):
                self.assertIsNone(actions_editor.public_gate(ValueError(message)))
        self.assertIsNone(actions_editor.public_gate(ValueError('invalid weekly prose: title', CANARY)))

    def test_all_known_weekly_labels_are_fixed_and_unrelated_errors_stay_generic(self):
        expected = {
            'invalid weekly fields: roundup': 'weekly-fields-roundup',
            'invalid weekly fields: news': 'weekly-fields-news',
            'invalid weekly fields: social': 'weekly-fields-social',
            'invalid weekly fields: quiet': 'weekly-fields-quiet',
            'invalid weekly fields: theme': 'weekly-fields-theme',
            'invalid weekly count: social': 'weekly-count-social',
            'invalid weekly count: quiet': 'weekly-count-quiet',
            'invalid weekly count: theme': 'weekly-count-theme',
            'invalid weekly evidence: news': 'weekly-evidence-news',
            'invalid weekly evidence: social': 'weekly-evidence-social',
            'invalid weekly evidence: quiet': 'weekly-evidence-quiet',
            'invalid weekly evidence: theme': 'weekly-evidence-theme',
            'duplicate or wrong-section evidence: news': 'weekly-duplicate-news',
            'duplicate or wrong-section evidence: social': 'weekly-duplicate-social',
            'weekly evidence exceeds prompt budget': 'weekly-prompt-budget',
            'not enough eligible stories for news and quiet sections': 'weekly-candidates',
            'weekly delta limit exceeded': 'weekly-delta-limit',
        }
        for message, label in expected.items():
            with self.subTest(message=message):
                self.assertEqual(actions_editor.public_gate(ValueError(message)), label)
        self.assertIsNone(actions_editor.public_gate(KeyError('invalid weekly prose: title')))

    def test_actions_entry_point_reports_weekly_prose_without_echoing_model_text(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copytree(ROOT / 'scripts', root / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
            (root / 'gather').mkdir()
            (root / 'weekly').mkdir()
            (root / 'digests').mkdir()
            today = dt.datetime.now(dt.timezone.utc).date()
            end = today - dt.timedelta(days=(today.weekday() - 3) % 7)
            for i in range(7):
                day = (end - dt.timedelta(days=6-i)).isoformat()
                (root / 'digests' / f'{day}.md').write_text(
                    f'# {day} :: AI DAILY DIGEST\n\n> **📊 TODAY:** 1 stories · 3 sources\n\n'
                    f'## 🧠 Models & Releases\n- 10 🟡 **Report {i}.** A report. '
                    f'Sources: [Source](https://www.site.test/a{i})\n')
            bad = answer()
            bad['social'] = []  # The synthetic seven days have no social data.
            bad['news'][0]['title'] = CANARY
            model = 'gpt-6.1-terra'
            trace = [
                {'type': 'model.call_finished', 'data': {'outcome': 'success'}},
                {'type': 'session.usage_checkpoint', 'data': {'promptCacheBreakState': [
                    {'models': {model: {'model': model, 'tool_count': 0, 'tools': []}}}]}},
                {'type': 'assistant.message', 'data': {'content': json.dumps(bad)}},
            ]
            cli = root / 'copilot'
            cli.write_text('#!/bin/sh\ncat >/dev/null\n' + 'printf "%s\\n" ' +
                           shlex.join([json.dumps(event) for event in trace]) + '\n')
            cli.chmod(0o700)
            env = dict(RUNNER_TEMP=temporary, TMPDIR=temporary, HOME=temporary, GITHUB_TOKEN=CANARY,
                       KIND='weekly', GITHUB_EVENT_NAME='workflow_dispatch', EDITION_DAY=today.isoformat())
            result = subprocess.run([sys.executable, '-B', str(root / 'scripts/actions_release.py'), 'draft'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, 'Edition stage rejected (ValueError; gate=weekly-prose-title).\n')
        self.assertNotIn(CANARY, result.stderr + result.stdout)
        self.assertNotIn(temporary, result.stderr + result.stdout)
        self.assertFalse((root / 'gather/weekly.md').exists())


if __name__ == '__main__':
    unittest.main()
