"""Open-web Kagi lanes must not admit undated or hub-shaped pages."""
import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import merge_score as ms


def kagi_lane_names():
    tree = ast.parse((ROOT / 'scripts' / 'fetchers' / 'kagi.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, 'id', '') == 'QUERIES' for t in node.targets):
            return {entry[0] for entry in ast.literal_eval(node.value)}
    raise AssertionError('QUERIES not found in fetchers/kagi.py')


def write_lane(folder, lane, results):
    kdir = Path(folder) / 'kagi'
    kdir.mkdir(exist_ok=True)
    (kdir / f'{lane}.json').write_text(json.dumps({'data': {'search': results}}), encoding='utf-8')


class OpenWebKagiLaneTests(unittest.TestCase):
    def test_lane_names_exist_and_exclude_single_outlet_searches(self):
        lanes = kagi_lane_names()
        self.assertTrue(ms.OPEN_WEB_KAGI_LANES <= lanes, ms.OPEN_WEB_KAGI_LANES - lanes)
        for single_outlet in ('reuters', 'apnews', 'bloomberg', 'wsj'):
            self.assertIn(single_outlet, lanes)
            self.assertNotIn(single_outlet, ms.OPEN_WEB_KAGI_LANES)

    def test_open_web_lane_keeps_only_dated_story_shaped_results(self):
        story = 'https://www.therecursive.com/warsaw-based-viktor-raises-100m-series-b-at-a-2b-valuation/'
        dated_slug = 'https://example.com/news/2026/12/20/startup-raises-series-a-for-inference-chips'
        with tempfile.TemporaryDirectory() as folder:
            write_lane(folder, 'funding', [
                # Shapes seen in archived runs that must not become news.
                {'url': 'https://aifunding.me/insights/ai-startup-funding-explained-complete-2026-guide',
                 'title': 'AI startup funding explained: complete 2026 guide'},
                {'url': 'https://aifundingtracker.com/', 'title': 'AI Funding Tracker',
                 'time': '2026-12-19T15:38:27Z'},
                {'url': 'https://aifundingtracker.com/ai-funding-statistics/', 'title': 'AI funding statistics'},
                {'url': 'https://techcrunch.com/category/fundraising/', 'title': 'Fundraising | TechCrunch'},
                {'url': 'https://www.anthropic.com/news/anthropic-raises-series-e-at-usd61-5b-post-money-valuation',
                 'title': 'Anthropic raises Series E'},
                # Real stories: a dated long slug, and a date in the URL.
                {'url': story, 'title': 'Viktor raises $100M Series B', 'time': '2026-12-19T09:00:00Z'},
                {'url': dated_slug, 'title': 'Startup raises Series A'},
                # Untrusted URL that makes urlparse raise; must be skipped, not crash the edition.
                {'url': 'https://[example.com/2026/12/20/startup-raises-series-a-for-chips',
                 'title': 'Malformed', 'time': '2026-12-20T09:00:00Z'},
            ])
            urls = [row['url'] for row in ms.load_kagi(folder)]
        self.assertEqual(sorted(urls), sorted([story, dated_slug]))

    def test_single_outlet_lane_keeps_undated_articles_for_layer_three(self):
        article = 'https://apnews.com/article/openai-daughter-ai-eim1-872f0e7ed6e61a5b9e47910426a00bf8'
        with tempfile.TemporaryDirectory() as folder:
            write_lane(folder, 'apnews', [{'url': article, 'title': 'An AP story'}])
            rows = ms.load_kagi(folder)
        self.assertEqual([row['url'] for row in rows], [article])


if __name__ == '__main__':
    unittest.main()
