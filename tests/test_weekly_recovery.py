"""Exercise the date pinned by editions.yml through the real release driver."""
import datetime as dt
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import actions_release as release


class WeeklyRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.enterContext(patch.object(release, 'ROOT', self.root))
        for name in ('digests', 'weekly'):
            (self.root / name).mkdir()
        self.env = {'KIND': 'weekly', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                    'EDITION_DAY': '2026-12-19', 'RUNNER_TEMP': tmp}
        self.days = [self.root / 'digests' / f'2026-12-{d}.md' for d in range(11, 18)]
        for daily in self.days:
            daily.write_text('fixture')

    def phase(self, name, today='2026-12-19'):
        instant = dt.datetime.fromisoformat(today + 'T01:30:00+00:00')
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, 'argv', ['driver', name]), \
                patch.object(release.dt, 'datetime', wraps=dt.datetime) as clock:
            clock.now.return_value = instant
            release.main()

    def test_manual_preflight_selects_exact_window_despite_newer_daily(self):
        (self.root / 'digests/2026-12-18.md').write_text('out of window')
        with patch.object(release, 'run') as run:
            try:
                self.phase('preflight')
            except ValueError as exc:
                self.fail(f'manual Saturday recovery rejected: {exc}')
            run.assert_called_once_with('weekly_ledger.py', *self.days)

    def test_refuse_weekly_page_even_if_its_source_is_missing(self):
        page = self.root / 'docs/weekly/2026-W51.html'
        page.parent.mkdir(parents=True)
        page.write_text('already published')
        with patch.object(release, 'run') as run, self.assertRaisesRegex(ValueError, 'already exists'):
            self.phase('preflight')
        run.assert_not_called()
        self.assertEqual(page.read_text(), 'already published')

    def test_incomplete_window_does_not_slide_or_follow_a_symlink(self):
        newer = self.root / 'digests/2026-12-18.md'
        newer.write_text('newer edition')
        self.days[0].unlink()
        for link in (False, True):
            with self.subTest(symlink=link), tempfile.TemporaryDirectory() as tmp:
                self.env['RUNNER_TEMP'] = tmp
                if link:
                    self.days[0].symlink_to(newer)
                with patch.object(release, 'run') as run, self.assertRaisesRegex(ValueError, 'shifted window'):
                    self.phase('preflight')
                run.assert_not_called()

    def test_weekly_manual_label_matches_behavior(self):
        wf = (ROOT / '.github/workflows/editions.yml').read_text()
        self.assertIn('weekly uses the latest Thursday UTC', wf)
        self.assertIn('EDITION_DAY=$(date -u +%F)', wf)

    def test_manual_window_stays_fixed_until_next_thursday_including_new_year(self):
        end = dt.date(2026, 12, 31)
        for offset in range(7):
            day = end + dt.timedelta(days=offset)
            with self.subTest(day=day):
                target = release.edition_end('weekly', day, 'workflow_dispatch')
                self.assertEqual(target, end)
                self.assertEqual(release.path_for('weekly', target), Path('weekly/2026-W53.md'))
                self.assertEqual(release.edition_end('daily', day, 'workflow_dispatch'), day)
        following = dt.date(2027, 1, 7)
        self.assertEqual(release.edition_end('weekly', following, 'workflow_dispatch'), following)

    def test_only_manual_runs_can_recover_a_week(self):
        for event in ('schedule', 'push', ''):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, 'Thursday'):
                self.env['GITHUB_EVENT_NAME'] = event
                self.phase('preflight')
        self.env.update(GITHUB_EVENT_NAME='schedule', EDITION_DAY='2026-12-17')
        with patch.object(release, 'run') as run:
            self.phase('preflight', '2026-12-17')
            run.assert_called_once_with('weekly_ledger.py', *self.days)

    def test_existing_source_stops_before_drafting(self):
        existing = self.root / 'weekly/2026-W51.md'
        existing.write_text('published')
        with patch.object(release, 'draft') as draft, self.assertRaisesRegex(ValueError, 'already exists'):
            self.phase('draft')
        draft.assert_not_called()
        self.assertEqual(existing.read_text(), 'published')

    def test_draft_and_live_use_the_same_pin_across_a_week_boundary(self):
        self.env['EDITION_DAY'] = '2026-12-23'
        with patch.object(release, 'draft') as draft, patch.object(release, 'confirm_live') as verify:
            self.phase('draft', '2026-12-23')
            draft.assert_called_once_with('weekly', dt.date(2026, 12, 17), self.root / 'gather')
            self.phase('live', '2026-12-24')
            verify.assert_called_once_with('weekly', '2026-W51')

    def test_recovery_cannot_bypass_the_utc_rollover_guard(self):
        for kind in ('daily', 'weekly'):
            self.env['KIND'] = kind
            for phase in ('preflight', 'draft', 'validate', 'build'):
                with self.subTest(kind=kind, phase=phase), self.assertRaisesRegex(ValueError, 'date changed'):
                    self.phase(phase, '2026-12-20')
