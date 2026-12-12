"""The wrappers must report PUBLISHED, never "a file exists", and must never leave a dirty tree.

Incident, 2026-12-10: the weekly brief's step 7 was an exact-tag grep that could never match, so
Copilot stopped before committing. The wrapper then called a fresh-looking local file a success
(weekly_is_fresh read local files only), the social tail linked a 404, and 255 stranded files made
the next two daily runs refuse to start.

These tests drive the real wrapper scripts against REAL git repositories (a bare origin plus a
clone), with a scripted fake `copilot`. A fake git could not show that a stash really holds the
stranded files or that local main really went back to origin/main.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SLUG = "2026-W50"

FAKE_COPILOT = r"""#!/bin/bash
set -u
slug="$AIG_SLUG"
write_files() {
  mkdir -p weekly docs/weekly
  { echo "# ${slug} :: AI Weekly Roundup: Week of Dec 4 to Dec 10"; echo
    for i in $(seq 1 200); do echo "Line $i of filler that makes this file comfortably larger than four kilobytes."; done
  } > "weekly/${slug}.md"
  printf '<html><body><h1>AIGREGATOR</h1><h1 id="x">%s :: AI Weekly Roundup: Week of Dec 4 to Dec 10 <a class="permalink" href="#x">#</a></h1></body></html>\n' "$slug" > "docs/weekly/${slug}.html"
  echo "<index>" > docs/weekly/index.html
}
commit() { git add -A && git -c user.name=t -c user.email=t@t commit -q -m weekly; }
case "$FAKE_MODE" in
  publish)             write_files; commit; git push -q origin main; echo "STATUS: OK ${slug} https://aigregator.news/weekly/${slug}.html";;
  stop-before-commit)  write_files; echo "STATUS: FAIL rendered H1 exact-tag verification returned exit 1";;
  ok-unpushed)         write_files; commit; echo "STATUS: OK ${slug} url";;
  ok-uncommitted)      write_files; echo "STATUS: OK ${slug} url";;
  no-status)           write_files; echo "I did some work and have no status line";;
  fail-but-published)  write_files; commit; git push -q origin main; echo 'STATUS: FAIL something odd happened after the push';;
  bad-title)           write_files; sed -i 's/AI Weekly Roundup/Something Else/' "docs/weekly/${slug}.html"; commit; git push -q origin main; echo "STATUS: OK ${slug} url";;
  quoted-failure)      write_files; echo 'STATUS: FAIL he said "no" and a \backslash';;
  daily-fail-dirty)    echo "junk" > docs-junk.txt; echo "edited" >> README.md; echo "STATUS: FAIL boom";;
  daily-ok-no-digest)  echo "junk" > docs-junk.txt; echo "STATUS: OK published 2026-12-12 with 24 stories";;
  publish-messy)       write_files; commit; git push -q origin main; echo "leftover" > leftover.tmp; echo "STATUS: OK ${slug} https://aigregator.news/weekly/${slug}.html";;
  publish-tiny)        write_files; head -c 300 "weekly/${slug}.md" > "weekly/${slug}.tmp" && mv "weekly/${slug}.tmp" "weekly/${slug}.md"; commit; git push -q origin main; echo "STATUS: OK ${slug} url";;
  split-md-first)      write_files; git add weekly && git -c user.name=t -c user.email=t@t commit -q -m md; git push -q origin main; git add docs && git -c user.name=t -c user.email=t@t commit -q -m pages; echo "STATUS: OK ${slug} url";;
  split-html-first)    write_files; git add docs && git -c user.name=t -c user.email=t@t commit -q -m pages; git push -q origin main; git add weekly && git -c user.name=t -c user.email=t@t commit -q -m md; echo "STATUS: OK ${slug} url";;
esac
exit 0
"""


def _env(root: Path, **extra: str) -> dict:
    home = root / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "AIG_"))}
    env.update(HOME=str(home), GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               AIG_PYTHON=sys.executable, AIG_SLUG=SLUG, **extra)
    return env


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, env=env or _env(repo.parent))
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


class WrapperCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        origin, self.repo = self.root / "origin.git", self.root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        self.repo.mkdir()
        self.env = _env(self.root)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "remote", "add", "origin", str(origin))
        shutil.copytree(REPO / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (self.repo / "scripts" / "copilot_weekly_brief.md").write_text("brief\n")
        (self.repo / "scripts" / "copilot_digest_brief.md").write_text("brief\n")
        (self.repo / ".gitignore").write_text("__pycache__/\n")
        (self.repo / "README.md").write_text("readme\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        fakebin = self.root / "bin"
        fakebin.mkdir()
        (fakebin / "copilot").write_text(FAKE_COPILOT)
        (fakebin / "copilot").chmod(0o700)
        self.env.update(AIG_REPO=str(self.repo), AIG_COPILOT=str(fakebin / "copilot"),
                        AIG_LOG=str(self.root / "wrapper.log"), AIG_HANDOFF=str(self.root / "handoff.json"))

    def run_wrapper(self, name: str, mode: str, extra_env: dict | None = None):
        env = {**self.env, "FAKE_MODE": mode, **(extra_env or {})}
        return subprocess.run(["bash", str(self.repo / "scripts" / name)], env=env, text=True,
                              capture_output=True, timeout=120)

    def broken_quarantine_env(self) -> dict:
        """A git that cannot stash or reset: the quarantine fails, so the later checks are the only guard."""
        shim = self.root / "shim"
        shim.mkdir(exist_ok=True)
        real_git = shutil.which("git")
        (shim / "git").write_text(f'#!/bin/bash\nif [ "$1" = stash ] || [ "$1" = reset ]; then exit 1; fi\nexec {real_git} "$@"\n')
        (shim / "git").chmod(0o700)
        return {"PATH": str(shim) + os.pathsep + self.env["PATH"]}

    def handoff(self) -> dict:
        return json.loads(Path(self.env["AIG_HANDOFF"]).read_text())

    def porcelain(self) -> str:
        return git(self.repo, "status", "--porcelain")

    def stash_list(self) -> str:
        return git(self.repo, "stash", "list")

    def stash_files(self) -> set[str]:
        out = git(self.repo, "stash", "show", "--include-untracked", "--name-only", "stash@{0}")
        return set(out.splitlines())


class WeeklyWrapperTests(WrapperCase):
    def weekly(self, mode: str):
        return self.run_wrapper("aigregator_weekly.sh", mode)

    def test_a_published_roundup_is_reported_ok(self):
        out = self.weekly("publish")
        self.assertEqual(self.handoff()["status"], "OK", out.stdout)
        self.assertIn("weekly roundup", out.stdout)
        self.assertNotIn("FAIL", out.stdout)
        self.assertEqual(self.porcelain(), "")
        self.assertEqual(self.stash_list(), "")

    def test_the_2026_12_10_incident_stopped_before_commit_is_a_failure_and_leaves_a_clean_tree(self):
        out = self.weekly("stop-before-commit")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("FAIL", out.stdout)
        self.assertNotIn("roundup ::", out.stdout)
        self.assertEqual(self.porcelain(), "", "the failed run left the shared tree dirty")
        self.assertIn("aig-quarantine weekly", self.stash_list())
        self.assertIn("git stash list", out.stdout)
        self.assertEqual(self.stash_files(), {f"weekly/{SLUG}.md", f"docs/weekly/{SLUG}.html", "docs/weekly/index.html"})

    def test_status_ok_with_uncommitted_files_is_not_published(self):
        out = self.weekly("ok-uncommitted")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertEqual(self.porcelain(), "")
        self.assertIn("aig-quarantine weekly", self.stash_list())

    def test_status_ok_with_an_unpushed_commit_is_not_published_and_main_returns_to_origin(self):
        out = self.weekly("ok-unpushed")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertEqual(self.porcelain(), "")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "origin/main"))
        branches = git(self.repo, "branch", "--list", "quarantine/*")
        self.assertIn("quarantine/weekly-", branches)
        branch = branches.strip().lstrip("* ").split()[0]
        self.assertEqual(git(self.repo, "show", f"{branch}:weekly/{SLUG}.md").splitlines()[0],
                         f"# {SLUG} :: AI Weekly Roundup: Week of Dec 4 to Dec 10")
        self.assertIn("quarantine/weekly-", out.stdout)

    def test_a_run_with_no_status_line_fails_and_is_quarantined(self):
        out = self.weekly("no-status")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertEqual(self.porcelain(), "")
        self.assertIn("aig-quarantine weekly", self.stash_list())

    def test_a_pushed_page_whose_rendered_title_is_wrong_is_not_published(self):
        out = self.weekly("bad-title")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("FAIL", out.stdout)

    def test_a_reported_failure_after_a_real_push_is_still_recognised_as_published(self):
        out = self.weekly("fail-but-published")
        self.assertEqual(self.handoff()["status"], "OK", out.stdout)
        self.assertIn("reported a failure", out.stdout)

    def test_the_handoff_stays_valid_json_when_the_failure_text_has_quotes_and_backslashes(self):
        self.weekly("quoted-failure")
        data = self.handoff()
        self.assertEqual(data["status"], "FAIL")
        self.assertNotIn('"', data["detail"].replace("\\\"", ""))

    def test_a_published_roundup_with_leftovers_is_ok_and_the_leftovers_are_quarantined(self):
        out = self.weekly("publish-messy")
        self.assertEqual(self.handoff()["status"], "OK", out.stdout)
        self.assertEqual(self.porcelain(), "", "a messy success must not poison the next scheduled run")
        self.assertEqual(self.stash_files(), {"leftover.tmp"})
        self.assertIn("aig-quarantine weekly", out.stdout)

    def test_if_the_quarantine_cannot_stash_a_dirty_tree_success_is_still_refused(self):
        out = self.run_wrapper("aigregator_weekly.sh", "ok-uncommitted", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("WARNING", out.stdout)
        self.assertIn("not published", out.stdout)

    def test_if_the_quarantine_cannot_reset_an_unpushed_commit_success_is_still_refused(self):
        out = self.run_wrapper("aigregator_weekly.sh", "ok-unpushed", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("WARNING", out.stdout)
        self.assertIn("not published", out.stdout)

    def test_the_fail_override_cannot_be_fooled_by_a_fresh_unpublished_file(self):
        # The 2026-12-10 bug: copilot said FAIL, a fresh-looking local file existed, the wrapper called it OK.
        out = self.run_wrapper("aigregator_weekly.sh", "stop-before-commit", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertTrue((self.repo / "weekly" / f"{SLUG}.md").exists(), "the stranded file must still be there for this to prove anything")
        self.assertNotIn("roundup ::", out.stdout)

    def test_a_published_roundup_is_not_called_ok_while_the_shared_tree_is_still_dirty(self):
        out = self.run_wrapper("aigregator_weekly.sh", "publish-messy", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("WARNING", out.stdout)
        self.assertTrue((self.repo / "leftover.tmp").exists(), "the leftover must still be there for this to prove anything")

    def test_a_truncated_roundup_is_not_published_even_when_pushed(self):
        out = self.weekly("publish-tiny")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("not published", out.stdout)

    def test_a_page_that_never_reached_origin_is_not_published_even_with_the_markdown_pushed(self):
        # The user-visible 12-10 symptom: the roundup source is out, but its page would 404.
        # The quarantine is broken on purpose and the tree is clean, so only the origin check can catch it.
        out = self.run_wrapper("aigregator_weekly.sh", "split-md-first", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("not published", out.stdout)
        self.assertTrue((self.repo / "docs" / "weekly" / f"{SLUG}.html").exists())

    def test_markdown_missing_from_origin_is_not_published_even_with_the_page_pushed(self):
        out = self.run_wrapper("aigregator_weekly.sh", "split-html-first", self.broken_quarantine_env())
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("not published", out.stdout)
        self.assertTrue((self.repo / "weekly" / f"{SLUG}.md").exists())

    def test_a_dirty_tree_before_the_run_is_refused_and_never_touched(self):
        (self.repo / "README.md").write_text("someone's work in progress\n")
        out = self.weekly("publish")
        self.assertEqual(self.handoff()["status"], "FAIL", out.stdout)
        self.assertIn("dirty", out.stdout)
        self.assertEqual(self.stash_list(), "", "must never quarantine work the run did not make")
        self.assertEqual((self.repo / "README.md").read_text(), "someone's work in progress\n")
        self.assertFalse((self.repo / "weekly").exists(), "copilot must not have been launched")

    def test_an_existing_roundup_is_skipped_not_rebuilt(self):
        (self.repo / "weekly").mkdir()
        (self.repo / "weekly" / f"{SLUG}.md").write_text("# already here\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "weekly")
        git(self.repo, "push", "-q", "origin", "main")
        out = self.weekly("publish")
        self.assertEqual(self.handoff()["status"], "SKIP", out.stdout)


class DailyWrapperQuarantineTests(WrapperCase):
    def daily(self, mode: str):
        self.env["AIG_RUN_DIR"] = str(self.root / "run")
        (self.root / "run").mkdir(exist_ok=True)
        return self.run_wrapper("aigregator_digest.sh", mode)

    def test_a_failed_daily_does_not_leave_the_tree_dirty_for_the_next_run(self):
        out = self.daily("daily-fail-dirty")
        self.assertIn("FAIL", out.stdout, out.stderr)
        self.assertEqual(self.porcelain(), "", "the failed run left the shared tree dirty")
        self.assertIn("aig-quarantine daily", self.stash_list())
        self.assertEqual(self.stash_files(), {"docs-junk.txt", "README.md"})
        self.assertEqual((self.repo / "README.md").read_text(), "readme\n")

    def test_a_daily_that_claims_ok_but_fails_validation_is_quarantined_too(self):
        out = self.daily("daily-ok-no-digest")
        self.assertIn("FAIL", out.stdout, out.stderr)
        self.assertNotIn("updated", out.stdout)
        self.assertEqual(self.porcelain(), "")
        self.assertIn("aig-quarantine daily", self.stash_list())

    def test_a_dirty_tree_before_the_daily_is_refused_and_never_touched(self):
        (self.repo / "README.md").write_text("someone's work in progress\n")
        out = self.daily("daily-fail-dirty")
        self.assertIn("dirty", out.stdout)
        self.assertEqual(self.stash_list(), "")
        self.assertEqual((self.repo / "README.md").read_text(), "someone's work in progress\n")
        self.assertFalse((self.repo / "docs-junk.txt").exists(), "copilot must not have been launched")


class DeployedCopiesMatch(unittest.TestCase):
    """The installed wrappers must be byte-identical to the repo copies they are tested as."""

    def test_installed_copies_match_when_present(self):
        installed = Path.home() / ".hermes" / "scripts"
        checked = 0
        for name in ("aigregator_digest.sh", "aigregator_weekly.sh"):
            deployed = installed / name
            if deployed.exists():
                checked += 1
                self.assertEqual(deployed.read_bytes(), (REPO / "scripts" / name).read_bytes(),
                                 f"{deployed} differs from scripts/{name}; redeploy it")
        if not checked:
            self.skipTest("no installed wrappers on this machine")


if __name__ == "__main__":
    unittest.main()
