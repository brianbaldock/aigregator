import datetime as dt
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import actions_release as release
import gather
import kagi

class ReleaseTests(unittest.TestCase):
    def test_only_current_editions(self):
        day=dt.date(2026,12,17)
        self.assertEqual(release.path_for('daily',day),Path('digests/2026-12-17.md'))
        self.assertEqual(release.path_for('weekly',day),Path('weekly/2026-W51.md'))
        for kind,end in [('weekly',day-dt.timedelta(days=1)),('other',day)]:
            with self.assertRaises(ValueError): release.path_for(kind,end)

    def test_digest_binding_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); dest=root/'today.md'; incoming=root/'candidate.md'
            data=b'# 2026-12-17 :: Test\n'
            sha=hashlib.sha256(data).hexdigest()
            incoming.write_bytes(data+b'modified')
            with self.assertRaises(ValueError): release.install(incoming,dest,sha)
            self.assertFalse(dest.exists())
            incoming.write_bytes(data); release.install(incoming,dest,sha)
            self.assertEqual(dest.read_bytes(), data)
            with self.assertRaises(FileExistsError): release.install(incoming,dest,sha)
            link=root/'other';link.symlink_to(incoming)
            with self.assertRaises(ValueError): release.install(link,root/'new',sha)

    def test_pending_is_not_success(self):
        with patch('verify_run.evaluate', return_value={'status':'pending'}):
            with self.assertRaises(ValueError): release.confirm_live('daily','2026-12-13')

    def test_only_kagi_inherits_search_secret(self):
        with patch.dict(os.environ,{'KAGI_API_TOKEN_V1':'fixture'},clear=True):
            self.assertEqual(kagi.load_token('KAGI_API_TOKEN_V1'),'fixture')
            for name,cmd,extra in gather._sources('test'):
                with patch('gather.subprocess.Popen') as launch:
                    gather._launch(cmd,extra)
                    self.assertEqual('KAGI_API_TOKEN_V1' in launch.call_args.kwargs['env'], name=='kagi')

    def test_workflow_guards(self):
        pages = (ROOT/'.github/workflows/pages.yml').read_text()
        self.assertNotIn("if: inputs.revision != ''", pages)
        self.assertIn('REVISION: ${{ inputs.revision || github.sha }}', pages)
        self.assertIn('git ls-remote', pages.split('  deploy:\n')[-1])
        wf=(ROOT/'.github/workflows/editions.yml').read_text()
        self.assertIn('America/Los_Angeles',wf)
        self.assertIn('AIG_ACTIONS_ENABLED',wf)
        self.assertIn('AIG_ACTIONS_PUBLISH',wf)
        self.assertNotIn('pull_request',wf)
        candidate,rest=wf.split('\n  publish:\n')
        self.assertNotIn('contents: write',candidate)
        self.assertNotIn('copilot-requests: write',rest)
        self.assertNotIn('KAGI_API_TOKEN_V1',rest)
        self.assertIn('digest-mismatch: error',rest)
        self.assertIn('needs: [publish, pages]',rest)
        self.assertNotIn('--allow-all',wf)
        self.assertEqual(wf.count('secrets.KAGI_API_TOKEN_V1'),1)
