"""Exercise the public Actions entry point without external requests or publishing."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from textwrap import indent
import unittest
from unittest.mock import patch

import test_digest_contract as fixture
import test_publication_checks as provenance

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import actions_release as release
import edition_gates

PRIVATE = 'PRIVATE-CANARY-DO-NOT-LOG'


class BuildDiagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scripts = self.root / 'scripts'
        shutil.copytree(ROOT / 'scripts', self.scripts, ignore=shutil.ignore_patterns('__pycache__'))
        for folder in ('digests', 'incoming', 'gather'):
            (self.root / folder).mkdir()
        self.day = dt.datetime.now(dt.timezone.utc).date().isoformat()
        candidate = b'# Test edition\n\nOffline control.\n'
        (self.root / 'incoming/candidate.md').write_bytes(candidate)
        self.env = dict(HOME=tmp.name, RUNNER_TEMP=tmp.name, KIND='daily', EDITION_DAY=self.day,
                        EXPECTED_SHA=hashlib.sha256(candidate).hexdigest(), GITHUB_TOKEN=PRIVATE,
                        GITHUB_OUTPUT=str(self.root / 'output'), AIGREGATOR_SKIP_LIVE_CHECKS='1')

    def rejected(self, gate, phase='build'):
        result = subprocess.run([sys.executable, '-B', 'scripts/actions_release.py', phase],
                                env=self.env, cwd=self.root, capture_output=True, text=True, timeout=15)
        if phase in ('build', 'validate'):
            (self.root / f'digests/{self.day}.md').unlink(missing_ok=True)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / 'output').exists())
        self.assertFalse((self.root / 'candidate.md').exists())
        self.assertNotIn(PRIVATE, result.stdout + result.stderr)
        self.assertNotIn(str(self.root), result.stdout + result.stderr)
        self.assertEqual(result.stderr, f'Edition stage rejected (gate={gate}).\n')
        return result.stdout

    def inject_before_main(self, script, code):
        path = self.scripts / script
        original = (ROOT / 'scripts' / script).read_text()
        marker = '\nif __name__ == "__main__":'
        self.assertEqual(original.count(marker), 1)
        # write_digest imports validate_digest too. Mutate only the requested CLI.
        path.write_text(original.replace(marker, marker + '\n' + indent(code, '    ')))
        self.assertNotEqual(path.read_bytes(), (ROOT / 'scripts' / script).read_bytes())

    def test_live_link_categories_use_status_not_url_text(self):
        # Replace only the network boundary; never contact the site in CI. The
        # host root answers 200, so a 401/403 is specific to the cited URL.
        for status, gate in [(404, 'dead'), (410, 'dead'), (403, 'access'), (401, 'access'),
                             (400, 'live'), (418, 'live')]:
            with self.subTest(status=status):
                self.inject_before_main('build.py', f'''
import urllib.request, urllib.error, urllib.parse
class _RootOk:
    status = 200
    headers = None
    def __enter__(self): return self
    def __exit__(self, *exc): return False
def offline(req, **kwargs):
    if urllib.parse.urlparse(req.full_url).path in ('', '/'):
        return _RootOk()
    raise urllib.error.HTTPError(req.full_url, {status}, '{PRIVATE}', None, None)
urllib.request.urlopen = offline
''')
                data = f'# Test\n\n[HTTP 404 DEAD: {PRIVATE}](https://example.org/{status})\n'.encode()
                (self.root / 'incoming/candidate.md').write_bytes(data)
                self.env['EXPECTED_SHA'] = hashlib.sha256(data).hexdigest()
                # Host only, so a runner-only bot wall is identifiable; never the label or path.
                self.assertEqual(self.rejected('build-url-' + gate),
                                 f'Running build.py\nRejected link hosts: {gate} example.org\n')

    def test_bluesky_is_not_an_ordinary_dead_link(self):
        self.inject_before_main('build.py', f'''
import urllib.request
def offline(*args, **kwargs):
    raise OSError('HTTP 404 DEAD {PRIVATE}')
urllib.request.urlopen = offline
''')
        data = f'# Test\n\n[{PRIVATE}](https://bsky.app/profile/example.org/post/sample)\n'.encode()
        (self.root / 'incoming/candidate.md').write_bytes(data)
        self.env['EXPECTED_SHA'] = hashlib.sha256(data).hexdigest()
        self.rejected('build-url-bluesky')

    def test_build_io_and_dependency_errors(self):
        for failure, gate in [('OSError', 'io'), ('ImportError', 'dependency'), ('KeyError', 'build')]:
            with self.subTest(failure=failure):
                self.inject_before_main('build.py', f'def main(): raise {failure}("{PRIVATE}")\n')
                self.rejected('build-' + gate if gate != 'build' else gate)

    def test_bad_archive_encoding_is_not_a_link_failure(self):
        (self.root / 'digests/2001-01-01.md').write_bytes(b'\xff' + PRIVATE.encode())
        self.assertEqual(self.rejected('build-encoding'), 'Running build.py\n')

    def test_unexpected_render_errors_report_only_the_component(self):
        self.daily_fixture()
        for operation, gate in [('build_digest_pages', 'digests'), ('build_index', 'site'),
                                ('build_feeds', 'feeds'), ('build_weekly', 'weekly'),
                                ('build_sitemap', 'metadata')]:
            with self.subTest(operation=operation):
                self.inject_before_main('build.py', f'def {operation}(*args): raise KeyError("{PRIVATE}")\n')
                self.rejected('build-' + gate)

    def test_structural_error_in_older_digest_does_not_publish_a_url(self):
        (self.root / 'digests/2001-01-01.md').write_text(f'[{PRIVATE}](https://example.org/a//b)')
        self.assertEqual(self.rejected('build-url-structure'), 'Running build.py\n')

    def daily_fixture(self):
        # Real validations, offline input. No stubbed validator or invented live results.
        folder = self.root / 'gather'
        provenance.PublicationChecksTests().fixture(folder)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        items = [fixture.news_item(published=now)]
        manifest = json.loads((folder / 'gather_manifest.json').read_bytes())
        for entry in manifest.values():
            entry['collected_at'] = now
        raw = json.dumps(items).encode()
        manifest['rss']['outputs'][0]['sha256'] = hashlib.sha256(raw).hexdigest()
        (folder / 'rss_items.json').write_bytes(raw)
        (folder / 'digest_items.json').write_bytes(raw)
        (folder / 'curation.json').write_text(json.dumps(fixture.curation_for(items)))
        (folder / 'gather_manifest.json').write_text(json.dumps(manifest))
        shutil.copytree(ROOT / 'tools', self.root / 'tools')
        shutil.copytree(ROOT / 'templates', self.root / 'templates')
        shutil.copytree(ROOT / 'docs/assets', self.root / 'docs/assets')
        self.inject_before_main('build.py', '''
import urllib.request, urllib.error
def offline(req, **kwargs):
    raise urllib.error.HTTPError(req.full_url, 503, 'temporary', None, None)
urllib.request.urlopen = offline
''')

    def test_verified_candidate_still_hands_off_its_actual_hash(self):
        self.daily_fixture()
        result = subprocess.run([sys.executable, '-B', 'scripts/actions_release.py', 'validate'],
                                env=self.env, cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stdout.count('Running validate_digest.py'), 2)
        self.assertIn('Running verify_run.py', result.stdout)
        data = (self.root / 'candidate.md').read_bytes()
        self.assertEqual(data, (self.root / f'digests/{self.day}.md').read_bytes())
        self.assertEqual((self.root / 'output').read_text(), f'sha={hashlib.sha256(data).hexdigest()}\n')

    def test_source_validation_provenance(self):
        self.daily_fixture()
        (self.root / 'gather/rss_items.json').write_text('[]')
        out = self.rejected('source-provenance', 'validate')
        self.assertNotIn('Running build.py', out)

    def test_curator_and_writer_existing_exit_meanings(self):
        self.daily_fixture()
        cur = self.root / 'gather/curation.json'
        good = cur.read_bytes()
        for data, gate in [('bad', 'curate-input'), ('{}', 'curate-rejected')]:
            with self.subTest(gate=gate):
                cur.write_text(data)
                self.rejected(gate, 'validate')
        cur.write_bytes(good)
        for code, gate in [(3, 'curation'), (4, 'markdown')]:
            with self.subTest(gate=gate):
                self.inject_before_main('write_digest.py', f'raise SystemExit({code})')
                self.rejected('write-digest-' + gate, 'validate')

    def test_validator_labels_input_markdown_and_lineage(self):
        self.daily_fixture()
        for gate, change in [('input', "Path('gather/curation.json').write_text('bad')"),
                             ('markdown', "next(Path('digests').glob('*.md')).write_text('bad')"),
                             ('markdown', f"def validate_artifact(*a, **kw): raise ValueError('{PRIVATE}')")]:
            with self.subTest(change=change):
                path = self.root / 'gather/curation.json'
                before = path.read_bytes()
                self.inject_before_main('validate_digest.py', change + '\n')
                self.rejected('source-' + gate, 'validate')
                path.write_bytes(before)
        self.inject_before_main('validate_digest.py', 'pass\n')
        raw = self.root / 'gather/rss_items.json'
        raw.write_text(json.dumps([{'url': 'https://example.test/other'}]))
        path = self.root / 'gather/gather_manifest.json'
        manifest = json.loads(path.read_bytes())
        manifest['rss']['outputs'][0]['sha256'] = hashlib.sha256(raw.read_bytes()).hexdigest()
        path.write_text(json.dumps(manifest))
        self.rejected('source-lineage', 'validate')

    def test_real_rendered_validation_distinguishes_archive_drift(self):
        self.daily_fixture()
        self.inject_before_main('validate_digest.py', f'''
if '--docs' in sys.argv:
    Path('docs/archive.json').write_text('{PRIVATE}')
''')
        out = self.rejected('rendered-surfaces', 'validate')
        self.assertEqual(out.count('Running validate_digest.py'), 2)
        self.assertEqual((self.root / 'docs/archive.json').read_text(), PRIVATE)

    def test_seo_page_and_site_checks_are_separate(self):
        self.daily_fixture()
        for code, change in [('pages', f"(DOCS / 'index.html').write_text('{PRIVATE}')"),
                             ('sitemap', "(DOCS / 'sitemap.xml').unlink()"), ('empty', 'SHELL_PAGES = []')]:
            with self.subTest(code=code):
                self.inject_before_main('verify_seo.py', change + '\n')
                out = self.rejected('seo-' + code, 'validate')
                self.assertNotIn('Running verify_run.py', out)

    def test_noisy_child_cannot_spoof_a_different_gate_or_leak_output(self):
        self.daily_fixture()
        (self.scripts / 'verify_run.py').write_text(f'''
import os, sys
if __name__ == '__main__':
    assert '--local' in sys.argv
    assert not any(k in os.environ for k in ('GITHUB_TOKEN', 'GITHUB_OUTPUT', 'AIGREGATOR_SKIP_LIVE_CHECKS'))
    open('local-ran', 'x').close()
    print('::error::gate=build-url-dead {PRIVATE}')
    print('::warning::{PRIVATE}', file=sys.stderr)
    sys.exit({int(edition_gates.Build.URL_DEAD)})
''')
        out = self.rejected('verify-local', 'validate')
        self.assertTrue((self.root / 'local-ran').exists())
        self.assertTrue(out.endswith('Running verify_run.py\n'))
        self.assertNotIn('::', out)

    def test_wrong_candidate_hash_fails_before_build(self):
        self.env['EXPECTED_SHA'] = PRIVATE
        self.assertEqual(self.rejected('candidate-integrity'), '')

    def test_rebuild_checks_actual_surfaces(self):
        self.daily_fixture()
        self.inject_before_main('build.py', f'''
def main():
    (DOCS_DIR / 'index.html').write_text('{PRIVATE}')
    return 0
''')
        self.assertEqual(self.rejected('surfaces'), 'Running build.py\n')
        self.assertEqual((self.root / 'docs/index.html').read_text(), PRIVATE)

    def test_weekly_and_live_failures_never_interpolate_details(self):
        self.enterContext(patch.object(release, 'ROOT', self.root))
        source = self.root / '2026-W50.md'
        for size, gate in [(1, 'weekly-size'), (300, 'weekly-provenance')]:
            with self.subTest(gate=gate):
                source.write_text(PRIVATE * size)
                with self.assertRaises(ValueError) as error:
                    release.build('weekly', source)
                self.assertEqual(getattr(error.exception, 'gate', None), gate)
        for status, gate in [('pending', 'live-pending'), ('failed', 'live-verification')]:
            with self.subTest(gate=gate), patch('verify_run.evaluate', return_value={'status': status, 'detail': PRIVATE}):
                with self.assertRaises(ValueError) as error:
                    release.confirm_live('daily', self.day)
                self.assertEqual(getattr(error.exception, 'gate', None), gate)

    def test_untrusted_status_or_code_never_controls_a_public_label(self):
        self.assertEqual(release.GateError(PRIVATE).gate, 'unknown')
        for status in (-9, 1, 2, 255, edition_gates.SEO.EMPTY):
            self.assertEqual(release.GateError('build', status).gate, 'build')
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(edition_gates.rejection(edition_gates.SEO.EMPTY), 1)
