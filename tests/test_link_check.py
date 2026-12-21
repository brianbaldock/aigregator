"""Live link classification: only evidence about the link may fail an edition.

Fixtures for the wall signatures are copied from real responses captured from
the AIgregator VM on 2026-12-21 (Reuters/WSJ DataDome 401, Economist Cloudflare
challenge 403, Bloomberg unsigned Varnish 403). No test contacts the network.
"""
from email.message import Message
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build
from edition_gates import Build

ARTICLE = 'https://news.example.com/2026/12/21/story'
ROOT_URL = 'https://news.example.com/'


def headers(**pairs):
    msg = Message()
    for key, value in pairs.items():
        for v in (value if isinstance(value, list) else [value]):
            msg[key.replace('_', '-')] = v
    return msg


class Reply:
    def __init__(self, status, hdrs=None, body=b'', final_url=None):
        self.status, self.hdrs, self.body = status, hdrs if hdrs is not None else headers(), body
        self.final_url = final_url


class FakeNet:
    """Scripted replies per (method, url); the last reply for a key repeats."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def urlopen(self, req, timeout=None):
        key = (req.get_method(), req.full_url)
        self.calls.append(key)
        queue = self.script.get(key) or self.script.get(('*', req.full_url))
        if not queue:
            raise AssertionError(f'unexpected request {key}')
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        if reply.status >= 400:
            from io import BytesIO
            raise urllib.error.HTTPError(reply.final_url or req.full_url, reply.status, 'x',
                                         reply.hdrs, BytesIO(reply.body))

        class Ok:
            status, headers = reply.status, reply.hdrs
            def __enter__(self): return self
            def __exit__(self, *exc): return False
        return Ok()


def check(script, url=ARTICLE, record=None):
    build._ROOT_STATUS.clear()
    net = FakeNet(script)
    env = {'AIGREGATOR_LINK_FAILURES': str(record)} if record else {}
    with patch('urllib.request.urlopen', net.urlopen), patch('time.sleep') as sleep, \
            patch.dict('os.environ', env):
        result = build._check_one_url(url, 'label')
    return result, net.calls, sleep


DATADOME = headers(Server='CloudFront', X_Datadome='protected', X_DD_B='3',
                   Set_Cookie='datadome=abc; Max-Age=31536000; Domain=.example.com')
CLOUDFLARE = headers(Server='cloudflare', CF_Mitigated='challenge', CF_Ray='a6d812597ded0b47-SEA')
VARNISH = headers(Server='Varnish', Retry_After='0', Set_Cookie='visitor_id=01a2')


class LinkClassification(unittest.TestCase):
    def test_signed_bot_walls_pass_without_probing_the_root(self):
        for name, hdrs, status, body in [
                ('datadome', DATADOME, 401, b'<html>captcha-delivery</html>'),
                ('cloudflare', CLOUDFLARE, 403, b'<title>Just a moment...</title>'),
                ('cloudflare-title-with-ray', headers(Server='cloudflare', CF_Ray='a6d8'), 403,
                 b'<title>Just a moment...</title>'),
                ('cloudflare-challenge-script', headers(), 403,
                 b'<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'),
                ('akamai', headers(Server='AkamaiGHost'), 403, b'<H1>Access Denied</H1> Reference #18.1'),
                ('akamai-body', headers(), 403, b'<H1>Access Denied</H1>You don\'t have permission. '
                                                b'Reference #18.4f2d1402.1734567890.1a2b3c')]:
            with self.subTest(name):
                (cat, msg), calls, _ = check({('*', ARTICLE): [Reply(status, hdrs, body)]})
                self.assertIsNone(cat, msg)
                self.assertNotIn(('GET', ROOT_URL), calls)

    def test_publisher_pages_with_challenge_like_titles_are_not_walls(self):
        # No Cloudflare header: a publisher's own page that happens to say this is evidence.
        body = b'<title>Attention required: this article was removed</title>'
        (cat, msg), _, _ = check({('*', ARTICLE): [Reply(403, VARNISH, body)],
                                  ('GET', ROOT_URL): [Reply(200)]})
        self.assertEqual(cat, Build.URL_ACCESS, msg)

    def test_root_is_probed_once_per_host_and_recorded(self):
        other = 'https://news.example.com/2026/12/21/second'
        build._ROOT_STATUS.clear()
        net = FakeNet({('*', ARTICLE): [Reply(403, VARNISH)], ('*', other): [Reply(403, VARNISH)],
                       ('GET', ROOT_URL): [Reply(403, VARNISH)]})
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder, 'f.txt')
            with patch('urllib.request.urlopen', net.urlopen), patch('time.sleep'), \
                    patch.dict('os.environ', {'AIGREGATOR_LINK_FAILURES': str(record)}):
                self.assertEqual(build._check_one_url(ARTICLE, 'a'), (None, None))
                self.assertEqual(build._check_one_url(other, 'b'), (None, None))
            self.assertEqual(net.calls.count(('GET', ROOT_URL)), 1)
            self.assertEqual(set(record.read_text().splitlines()), {'walled news.example.com'})

    def test_unknown_root_is_transient_not_a_verdict(self):
        for name, root in [('timeout', TimeoutError('slow')), ('5xx', Reply(503)),
                           ('rate-limited', Reply(429))]:
            with self.subTest(name):
                (cat, msg), _, _ = check({('*', ARTICLE): [Reply(403, VARNISH)],
                                          ('GET', ROOT_URL): [root]})
                self.assertIsNone(cat, msg)

    def test_root_comes_from_the_final_redirect_target(self):
        short = 'https://short.example/abc'
        final = 'https://publisher.example/2026/12/21/story'
        (cat, msg), calls, _ = check({('*', short): [Reply(403, VARNISH, final_url=final)],
                                      ('GET', 'https://publisher.example/'): [Reply(200)]}, url=short)
        self.assertEqual(cat, Build.URL_ACCESS, msg)
        self.assertNotIn(('GET', 'https://short.example/'), calls)

    def test_host_wide_refusal_is_a_wall_not_link_rot(self):
        (cat, msg), calls, _ = check({('*', ARTICLE): [Reply(403, VARNISH)],
                                      ('GET', ROOT_URL): [Reply(403, VARNISH)]})
        self.assertIsNone(cat, msg)
        self.assertIn(('GET', ROOT_URL), calls)

    def test_url_specific_refusal_still_fails(self):
        for status in (401, 403):
            with self.subTest(status=status):
                (cat, msg), _, _ = check({('*', ARTICLE): [Reply(status, VARNISH)],
                                          ('GET', ROOT_URL): [Reply(200)]})
                self.assertEqual(cat, Build.URL_ACCESS)
                self.assertIn('root answers 200', msg)

    def test_head_failure_is_decided_by_get(self):
        for head in (403, 404, 405, 429):
            with self.subTest(head=head):
                (cat, msg), calls, _ = check({('HEAD', ARTICLE): [Reply(head)],
                                              ('GET', ARTICLE): [Reply(200)]})
                self.assertIsNone(cat, msg)
                self.assertEqual(calls, [('HEAD', ARTICLE), ('GET', ARTICLE)])

    def test_rate_limit_retries_once_then_is_transient(self):
        (cat, msg), calls, sleep = check({('*', ARTICLE): [Reply(429, headers(Retry_After='120'))]})
        self.assertIsNone(cat)
        self.assertTrue(msg.startswith('transient:'))
        self.assertEqual(calls, [('HEAD', ARTICLE), ('GET', ARTICLE), ('GET', ARTICLE)])
        sleep.assert_called_once_with(build.LINK_RETRY_AFTER_CAP)
        (cat, msg), _, _ = check({('HEAD', ARTICLE): [Reply(429)],
                                  ('GET', ARTICLE): [Reply(429), Reply(200)]})
        self.assertEqual((cat, msg), (None, None))

    def test_dead_and_unexpected_links_still_fail(self):
        for status, want in [(404, Build.URL_DEAD), (410, Build.URL_DEAD), (400, Build.URL_LIVE),
                             (418, Build.URL_LIVE)]:
            with self.subTest(status=status):
                (cat, _), _, _ = check({('*', ARTICLE): [Reply(status, CLOUDFLARE)],
                                        ('GET', ROOT_URL): [Reply(403, CLOUDFLARE)]})
                self.assertEqual(cat, want)

    def test_unsigned_cookie_names_do_not_count_as_walls(self):
        self.assertFalse(build._wall_signature(headers(Set_Cookie='session_px=1; csrf=2'), b''))
        self.assertTrue(build._wall_signature(headers(Set_Cookie=['a=1', '_pxhd=abc; path=/']), b''))
        self.assertFalse(build._wall_signature(None, b'<p>Access Denied</p>'))


class WeeklyLycheeConfig(unittest.TestCase):
    """The Pages-only Pagefind asset kept the weekly lychee job red since Oct 25."""

    def test_pagefind_asset_is_excluded_but_other_local_links_are_not(self):
        import re
        import tomllib
        config = tomllib.loads((ROOT / 'lychee.toml').read_text(encoding='utf-8'))
        patterns = [re.compile(p) for p in config['exclude']]
        docs = 'file:///home/runner/work/aigregator/aigregator/docs'
        self.assertIn('_pagefind/pagefind-ui.css', (ROOT / 'docs' / 'archive.html').read_text(encoding='utf-8'))
        for url in (f'{docs}/_pagefind/pagefind-ui.css', f'{docs}/_pagefind/pagefind-ui.js'):
            self.assertTrue(any(p.search(url) for p in patterns), url)
        for url in (f'{docs}/archive.html', f'{docs}/digests/2026-12-20.html', f'{docs}/assets/app.js'):
            self.assertFalse(any(p.search(url) for p in patterns), url)


if __name__ == '__main__':
    unittest.main()
