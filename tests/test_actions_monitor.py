import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))


class MonitorTests(unittest.TestCase):
    def test_handoff_only_after_live_proof(self):
        self.assertTrue((ROOT/'scripts/aigregator_monitor.py').is_file(), 'missing monitor')
        import aigregator_monitor as monitor
        from simplepost_weekly_handoff import load_handoff
        clock = dt.datetime(2026, 12, 10, 22, 45, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'handoff.json'
            with patch.object(monitor,'sync') as sync, patch.object(monitor,'verify') as verify:
                verify.return_value = {'status':'pending'}
                with self.assertRaises(ValueError): monitor.check('weekly',ROOT,path,clock)
                self.assertEqual(json.loads(path.read_text())['status'], 'FAIL')
                verify.return_value = {'status':'ok'}
                monitor.check('weekly',ROOT,path,clock)
                self.assertEqual(load_handoff(path, clock)['slug'],'2026-W50')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                sync.side_effect = ValueError('dirty branch')
                with self.assertRaises(ValueError): monitor.check('weekly',ROOT,path,clock)
                self.assertEqual(json.loads(path.read_text())['status'], 'FAIL')
                path.unlink(); sync.side_effect = None
                monitor.check('daily',ROOT,path,clock)
                self.assertFalse(path.exists())

    def test_no_unrelated_local_changes_touched(self):
        self.assertTrue((ROOT/'scripts/aigregator_monitor.py').is_file(), 'missing monitor')
        import aigregator_monitor as monitor
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            subprocess.run(['git','init','-q','-b','main',tmp],check=True)
            (folder/'local').write_text('preserve')
            with self.assertRaises(ValueError): monitor.sync(folder)
            self.assertEqual((folder/'local').read_text(),'preserve')
