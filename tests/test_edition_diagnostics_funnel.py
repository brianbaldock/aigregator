"""Public-safe diagnostics: fixed labels and counts, hosts only on a rejected build."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import actions_release
import build
from edition_gates import Build
import source_funnel as funnel


def candidate(url, *members):
    return {'url': url, 'source_urls': [{'url': u} for u in (url, *members)]}


class SourceFunnelTests(unittest.TestCase):
    def test_counts_cluster_members_and_never_echo_feed_text(self):
        secret = 'https://evil.example/::set-output name=x::IGNORE-PREVIOUS'
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'kagi').mkdir()
            Path(folder, 'kagi', 'reuters.json').write_text(json.dumps(
                {'data': {'search': [{'url': 'https://www.reuters.com/a-2026-12-21/'}] * 3}}))
            Path(folder, 'kagi', '::injected.json').write_text('{}')
            rows = [candidate('https://www.bloomberg.com/news/videos/2026-12-21/x',
                              'https://www.reuters.com/business/y-2026-12-21/', secret),
                    candidate('https://old.reddit.com/r/LocalLLaMA/comments/abc/x/')]
            Path(folder, 'digest_items.json').write_text(json.dumps(rows))
            Path(folder, 'curation.json').write_text(json.dumps({'items': {rows[0]['url']: {}}}))
            digest = Path(folder, 'd.md')
            digest.write_text('Sources: [Bloomberg](https://www.bloomberg.com/news/videos/2026-12-21/x), '
                              f'[odd]({secret})\n')
            lines = funnel.candidates_lines(folder) + funnel.selection_lines(folder, digest)
        text = '\n'.join(lines)
        self.assertNotIn('evil', text)
        self.assertNotIn('::', text)
        self.assertNotIn('injected', text)
        self.assertIn('Kagi lanes: reuters=3 apnews=0', lines[0])
        self.assertIn('candidates: reuters=1 ap=0 bloomberg=1', lines[1])
        self.assertIn('reddit=1', lines[1])
        self.assertIn('editor-kept: reuters=1 ap=0 bloomberg=1', lines[2])
        self.assertIn('reddit=0', lines[2])
        self.assertIn('rendered: reuters=0 ap=0 bloomberg=1', lines[3])
        for entry in lines[1:]:
            for pair in entry.split(': ', 1)[1].split(' '):
                key, value = pair.split('=')
                self.assertIn(key, funnel.LABELS)
                self.assertTrue(value.isdigit())

    def test_kagi_lanes_match_the_fetcher(self):
        sys.path.insert(0, str(ROOT / 'tests'))
        import test_kagi_open_web_lanes as lanes
        self.assertEqual(set(funnel.KAGI_LANES), lanes.kagi_lane_names())

    def test_logging_fault_never_blocks_an_edition(self):
        def boom():
            raise ValueError('https://private.example/path')
        with patch('builtins.print') as out:
            actions_release.funnel(boom)
        self.assertEqual(out.call_args.args, ('Source funnel unavailable.',))

    def test_driver_prints_the_funnel_after_merge_and_after_rendering(self):
        import ast
        tree = ast.parse((ROOT / 'scripts' / 'actions_release.py').read_text(encoding='utf-8'))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        calls = {ast.unparse(n.args[0].body) for n in ast.walk(main)
                 if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'funnel'}
        self.assertEqual(calls, {'source_funnel.candidates_lines(folder)',
                                 'source_funnel.selection_lines(folder, source)'})

    def test_walled_hosts_are_reported_separately_from_rejections(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'f.txt')
            target.write_text('walled www.economist.com\naccess blocked.example\n')
            self.assertEqual(actions_release.link_failure_report(target),
                             'Rejected link hosts: access blocked.example')
            self.assertEqual(actions_release.link_failure_report(target, categories=('walled',), prefix='W: '),
                             'W: walled www.economist.com')


class LinkFailureHostTests(unittest.TestCase):
    def test_recorder_writes_hosts_only_with_a_strict_charset(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'f.txt')
            with patch.dict(os.environ, {'AIGREGATOR_LINK_FAILURES': str(target)}):
                build._record_link_failure('https://www.CNBC.com/2026/12/21/story.html?x=1', Build.URL_ACCESS)
                build._record_link_failure('https://gone.example.org/a', Build.URL_DEAD)
                build._record_link_failure('https://user:pw@weird_host::x/a', Build.URL_ACCESS)
            self.assertEqual(target.read_text().splitlines(),
                             ['access www.cnbc.com', 'dead gone.example.org'])
            report = actions_release.link_failure_report(target)
        self.assertEqual(report, 'Rejected link hosts: access www.cnbc.com, dead gone.example.org')

    def test_report_revalidates_tampered_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'f.txt')
            target.write_text('access ok.example\n::error::x y\nlive https://a.example/p\naccess ok.example\n')
            self.assertEqual(actions_release.link_failure_report(target),
                             'Rejected link hosts: access ok.example')

    def test_live_check_records_the_failing_host(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'f.txt')
            env = {'AIGREGATOR_LINK_FAILURES': str(target)}
            with patch.dict(os.environ, env), \
                    patch.object(build, '_check_one_url', return_value=(Build.URL_ACCESS, 'HTTP 403')), \
                    patch.object(build, 'ROOT', Path(folder)):
                reasons = set()
                issues = build.validate_links_live('[x](https://blocked.example.com/p)', 'd', reasons=reasons)
            self.assertTrue(issues)
            self.assertEqual(reasons, {Build.URL_ACCESS})
            self.assertEqual(target.read_text(), 'access blocked.example.com\n')


if __name__ == '__main__':
    unittest.main()
