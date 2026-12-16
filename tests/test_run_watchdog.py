"""Controls for the run watchdog: scripts/verify_run.py and scripts/watchdog_issue.py."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import site_config  # noqa: E402
import verify_run  # noqa: E402
import watchdog_issue  # noqa: E402

FAKE_GH = Path(__file__).resolve().parent / "fake_gh.py"


class Site(BaseHTTPRequestHandler):
    payloads = {}

    def do_GET(self):
        body = self.payloads.get(self.path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class RepoCase(unittest.TestCase):
    """A fake checkout plus a fake live site."""

    def setUp(self):
        Site.payloads = {}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.saved_url = site_config.SITE_URL
        site_config.SITE_URL = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(setattr, site_config, "SITE_URL", self.saved_url)
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)

    def _stop_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def put(self, rel, data, live_route=None, live_data=None):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if live_route:
            Site.payloads[live_route] = data if live_data is None else live_data

    def daily(self, day, *, source=True, built=True, live=True, differ=None):
        if source:
            self.put(f"digests/{day}.md", b"# digest\n")
        if built:
            for route, rel in (("/", "index.html"), (f"/digests/{day}.html", f"digests/{day}.html"),
                               ("/feed.xml", "feed.xml"), ("/atom.xml", "atom.xml"),
                               ("/archive.json", "archive.json")):
                data = f"<built {rel}>".encode()
                alt = b"stale" if differ == route else None
                self.put(f"docs/{rel}", data, route if live else None, alt)

    RENDERED = (b'<html><body><h1>AIGREGATOR</h1><h1 id="x">2026-W50 :: AI Weekly Roundup: Dec 4 &amp; 10 '
                b'<a class="permalink" href="#x">#</a></h1></body></html>')

    def weekly(self, slug, *, live_index=True, stale_page=False, page=None, title="2026-W50 :: AI Weekly Roundup: Dec 4 & 10"):
        # Shaped like the real renderer: a site-name h1, then the title h1 with an id and a
        # permalink anchor. An exact `<h1>TITLE</h1>` grep can never match this.
        self.put(f"weekly/{slug}.md", f"# {title}\n".encode())
        self.put(f"docs/weekly/{slug}.html", page or self.RENDERED, f"/weekly/{slug}.html",
                 b"<an older page>" if stale_page else None)
        self.put("docs/weekly/index.html", b"<weekly index>", "/weekly/" if live_index else None)

    def check(self, kind, target, now, **kw):
        return verify_run.evaluate(kind, target, self.repo, utc(now), retries=1, delay=0, timeout=2, **kw)


class VerifyRunTests(RepoCase):
    def test_daily_schedule_respects_seattle_time_and_daylight_saving(self):
        # The production job is intended for 07:00 Seattle, with a 45-minute grace.
        self.assertEqual(verify_run.due_at("daily", "2026-12-15"), utc("2026-12-15T15:45:00"))
        self.assertEqual(verify_run.due_at("daily", "2026-07-15"), utc("2026-07-15T14:45:00"))
        self.assertEqual(verify_run.due_at("daily", "2026-03-08"), utc("2026-03-08T14:45:00"))
        self.assertEqual(verify_run.due_at("daily", "2026-11-01"), utc("2026-11-01T15:45:00"))

    def test_winter_watchdog_waits_through_grace_then_fails(self):
        early = self.check("daily", "2026-12-15", "2026-12-15T15:17:00")
        self.assertEqual(early["status"], "pending", early)
        late = self.check("daily", "2026-12-15", "2026-12-15T16:17:00")
        self.assertEqual((late["status"], late["class"]), ("failed", "not-committed"), late)

    def test_daily_workflow_checks_after_both_seasonal_due_times(self):
        workflow = (REPO / ".github/workflows/run-watchdog.yml").read_text()
        crons = re.findall(r"- cron:\s*'([^']+)'", workflow)
        self.assertEqual(crons.count("17 16 * * *"), 1, crons)
        self.assertNotIn("17 15 * * *", crons)
        self.assertEqual(crons.count("17 23 * * 4"), 1, crons)
        for day in ("2026-12-15", "2026-07-15"):
            self.assertLess(verify_run.due_at("daily", day), utc(f"{day}T16:17:00"))

    def test_daily_healthy(self):
        self.daily("2026-12-12")
        result = self.check("daily", "2026-12-12", "2026-12-12T16:17:00")
        self.assertEqual((result["status"], result["class"]), ("ok", "ok"))
        self.assertEqual([c["ok"] for c in result["checks"]], [True, True, True])

    def test_daily_missing_source_is_not_committed(self):
        result = self.check("daily", "2026-12-11", "2026-12-12T15:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-committed"))
        self.assertEqual(len(result["checks"]), 1, "later checks depend on the first and must not run")

    def test_missing_source_inside_the_grace_window_is_pending(self):
        result = self.check("daily", "2026-12-12", "2026-12-12T14:10:00")
        self.assertEqual(result["status"], "pending")

    def test_source_without_page_is_not_built(self):
        self.daily("2026-12-12", built=False)
        result = self.check("daily", "2026-12-12", "2026-12-12T16:17:00")
        self.assertEqual(result["class"], "not-built")

    def test_built_page_that_is_not_served_is_not_live(self):
        self.daily("2026-12-12", live=False)
        result = self.check("daily", "2026-12-12", "2026-12-12T16:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-live"))

    def test_live_bytes_that_differ_from_the_build_are_not_live(self):
        self.daily("2026-12-12", differ="/feed.xml")
        result = self.check("daily", "2026-12-12", "2026-12-12T16:17:00")
        self.assertEqual(result["class"], "not-live")
        self.assertIn("/feed.xml", result["checks"][-1]["detail"])

    def test_weekly_healthy(self):
        self.weekly("2026-W50")
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([c["name"] for c in result["checks"]],
                         ["source committed", "page built", "rendered title", "live surfaces"])

    def test_weekly_rendered_title_matches_as_text_not_as_an_exact_tag(self):
        # The 2026-12-10 failure: an exact `<h1>TITLE</h1>` grep can never match the real markup.
        self.weekly("2026-W50")
        page = (self.repo / "docs/weekly/2026-W50.html").read_bytes()
        self.assertNotIn(b"<h1>2026-W50 :: AI Weekly Roundup: Dec 4 & 10</h1>", page)
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00", local=True)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["checks"][-1]["name"], "rendered title")

    def test_weekly_page_that_lacks_its_own_title_is_not_built(self):
        self.weekly("2026-W50", page=b"<html><body><h1>AIGREGATOR</h1><h1>Something unrelated</h1></body></html>")
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-built"), result)
        self.assertEqual(result["checks"][-1]["name"], "rendered title")

    def test_weekly_markdown_without_a_title_line_is_not_built(self):
        self.weekly("2026-W50")
        (self.repo / "weekly/2026-W50.md").write_text("no heading here\n")
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-built"), result)

    def test_local_mode_never_fetches_the_live_site_and_has_no_grace_window(self):
        self.weekly("2026-W50")
        site_config.SITE_URL = "http://127.0.0.1:9"   # nothing listens here: a live fetch would fail
        ok = self.check("weekly", "2026-W50", "2026-12-10T23:17:00", local=True)
        self.assertEqual(ok["status"], "ok", ok)
        self.assertNotIn("live surfaces", [c["name"] for c in ok["checks"]])
        (self.repo / "docs/weekly/2026-W50.html").unlink()
        early = self.check("weekly", "2026-W50", "2026-12-10T10:00:00", local=True)   # BEFORE it is due
        self.assertEqual(early["status"], "failed", "a pre-push failure must never read as pending")
        self.assertEqual(early["class"], "not-built")

    def test_weekly_page_live_but_index_missing_is_not_live(self):
        self.weekly("2026-W50", live_index=False)
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual(result["class"], "not-live")

    def test_weekly_never_committed_is_failed_after_its_window(self):
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-committed"))

    def test_weekly_live_page_that_differs_from_the_build_is_not_live(self):
        self.weekly("2026-W50", stale_page=True)
        result = self.check("weekly", "2026-W50", "2026-12-10T23:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-live"))
        self.assertIn("/weekly/2026-W50.html", result["checks"][-1]["detail"])

    def test_an_empty_source_file_is_not_a_published_edition(self):
        self.daily("2026-12-12")
        (self.repo / "digests" / "2026-12-12.md").write_bytes(b"")
        result = self.check("daily", "2026-12-12", "2026-12-12T16:17:00")
        self.assertEqual((result["status"], result["class"]), ("failed", "not-committed"))
        self.assertIn("empty", result["checks"][0]["detail"])

    def test_targets_default_to_the_current_edition_and_week(self):
        now = utc("2026-12-10T23:17:00")
        self.assertEqual(verify_run.parse_target("daily", None, now), "2026-12-10")
        self.assertEqual(verify_run.parse_target("weekly", None, now), "2026-W50")

    def test_malformed_targets_are_rejected(self):
        now = utc("2026-12-10T23:17:00")
        for kind, bad in (("daily", "2026-12-1"), ("daily", "../etc/passwd"), ("daily", "2026-13-01"),
                          ("weekly", "2026-W99"), ("weekly", "2026-w50"), ("weekly", "W50")):
            with self.assertRaises(ValueError, msg=f"{kind} {bad}"):
                verify_run.parse_target(kind, bad, now)

    def test_due_times(self):
        self.assertEqual(verify_run.due_at("daily", "2026-12-12"), utc("2026-12-12T15:45:00"))
        self.assertEqual(verify_run.due_at("weekly", "2026-W50"), utc("2026-12-10T23:00:00"))

    def test_details_are_flattened_for_a_public_issue_body(self):
        cleaned = verify_run._clean("a | b `c` <d>\n\te")
        for forbidden in "|`<>\n\t":
            self.assertNotIn(forbidden, cleaned)

    def test_exit_codes(self):
        base = ["--repo", str(self.repo), "--retries", "1", "--delay", "0", "--timeout", "2"]
        self.assertEqual(verify_run.main(["--kind", "daily", "--target", "2026-12-11",
                                          "--now", "2026-12-12T15:17:00Z", *base]), 1)
        self.assertEqual(verify_run.main(["--kind", "daily", "--target", "2026-12-12",
                                          "--now", "2026-12-12T14:10:00Z", *base]), 0)
        self.assertEqual(verify_run.main(["--kind", "daily", "--target", "nope", *base]), 2)


class FakeGhCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state_path = self.tmp / "state.json"
        launcher = self.tmp / "gh"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_GH}" "$@"\n')
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
        self.gh = str(launcher)
        os.environ["FAKE_GH_STATE"] = str(self.state_path)
        self.addCleanup(os.environ.pop, "FAKE_GH_STATE", None)

    def seed(self, **state):
        state.setdefault("issues", [])
        self.state_path.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.state_path.read_text())


def failed_result(kind="daily", target="2026-12-11", klass="not-committed"):
    return {"kind": kind, "target": target, "status": "failed", "class": klass,
            "checked_at": "2026-12-12T15:17:00Z", "due_at": "2026-12-11T14:45:00Z",
            "checks": [{"name": "source committed", "ok": False, "detail": "missing: digests/2026-12-11.md"}]}


class WatchdogIssueTests(FakeGhCase):
    def test_failed_run_opens_one_labelled_issue_with_a_parseable_marker(self):
        self.seed()
        message = watchdog_issue.file_issue(failed_result(), "o/r", "https://example/run/1", self.gh)
        self.assertTrue(message.startswith("opened"))
        issues = self.state()["issues"]
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["title"], "[auto] daily 2026-12-11 not published")
        self.assertEqual({lab["name"] for lab in issue["labels"]}, {"bug", "run-failure", "auto-detected", "daily"})
        self.assertIn("<!-- aig-watchdog v1 kind=daily target=2026-12-11 class=not-committed -->", issue["body"])
        self.assertIn("https://example/run/1", issue["body"])

    def test_the_recheck_command_in_the_body_is_one_the_verifier_accepts(self):
        # The body tells whoever acts on the issue how to re-check the run. A command that
        # does not parse (exit 2) would send them to run something that cannot work.
        self.seed()
        result = failed_result(kind="weekly", target="2026-W50", klass="not-built")
        watchdog_issue.file_issue(result, "o/r", "", self.gh)
        body = self.state()["issues"][0]["body"]
        found = re.search(r"`python3 scripts/verify_run\.py ([^`]+)`", body)
        if found is None:
            self.fail(body)
        argv = found.group(1).split()
        self.assertEqual(argv, ["--kind", "weekly", "--target", "2026-W50"])
        self.assertIn(verify_run.main([*argv, "--local", "--repo", str(self.tmp)]), (0, 1))

    def test_an_open_issue_for_the_same_run_is_not_duplicated(self):
        self.seed(issues=[{"number": 5, "title": "[auto] daily 2026-12-11 not published", "state": "open",
                           "labels": [{"name": "run-failure"}], "comments": []}])
        message = watchdog_issue.file_issue(failed_result(), "o/r", "", self.gh)
        self.assertIn("#5", message)
        self.assertEqual(len(self.state()["issues"]), 1)

    def test_a_closed_issue_does_not_block_a_new_failure(self):
        self.seed(issues=[{"number": 5, "title": "[auto] daily 2026-12-11 not published", "state": "closed",
                           "labels": [{"name": "run-failure"}], "comments": []}])
        watchdog_issue.file_issue(failed_result(), "o/r", "", self.gh)
        self.assertEqual(len(self.state()["issues"]), 2)

    def test_healthy_and_pending_runs_never_touch_github(self):
        self.seed()
        for status in ("ok", "pending"):
            result = failed_result()
            result.update(status=status, **{"class": status})
            watchdog_issue.file_issue(result, "o/r", "", self.gh)
        self.assertEqual(self.state().get("calls", []), [])

    def test_malformed_results_are_rejected_before_any_call(self):
        self.seed()
        for patch in ({"kind": "daily; rm -rf"}, {"target": "../x"}, {"class": "weird"}, {"status": "maybe"}):
            result = failed_result()
            result.update(patch)
            with self.assertRaises(ValueError, msg=str(patch)):
                watchdog_issue.file_issue(result, "o/r", "", self.gh)
        self.assertEqual(self.state().get("calls", []), [])

    def test_dry_run_creates_nothing(self):
        self.seed()
        message = watchdog_issue.file_issue(failed_result(), "o/r", "", self.gh, dry_run=True)
        self.assertTrue(message.startswith("DRY RUN"))
        self.assertEqual(self.state()["issues"], [])


if __name__ == "__main__":
    unittest.main()
