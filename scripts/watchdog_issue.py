#!/usr/bin/env python3
"""Open (or leave alone) a GitHub issue for a failed run, from verify_run.py's JSON.

Runs in .github/workflows/run-watchdog.yml with the job's own GITHUB_TOKEN (issues: write), so
no personal token is involved and it works even when the host that runs the crons is down.

The issue body is composed only from constants and short sanitized check details; the machine
marker on its last line is a strict, parseable record of which run failed.  Anything that acts
on an issue should re-verify the run itself (scripts/verify_run.py) and not trust this text.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

KINDS = ("daily", "weekly")
CLASSES = ("not-committed", "not-built", "not-live")
EXPLAIN = {
    "not-committed": "the edition's source file is not on main, so the run never produced it or never pushed it",
    "not-built": "the source is on main but its page was never built",
    "not-live": "the page is built on main but the live site does not serve identical content "
                "(Pages deploy lag or failure)",
}
LABELS = {  # name -> (color, description); `bug` already exists in the repo
    "run-failure": ("b60205", "A scheduled run did not publish"),
    "auto-detected": ("5319e7", "Opened by the run watchdog"),
    "daily": ("0e8a16", "Daily digest run"),
    "weekly": ("1d76db", "Weekly roundup run"),
}
MARKER = "<!-- aig-watchdog v1 kind={kind} target={target} class={klass} -->"
_TARGET = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{4}-W\d{2})$")


def title_for(kind: str, target: str) -> str:
    return f"[auto] {kind} {target} not published"


def validate(result: dict) -> None:
    if result.get("kind") not in KINDS:
        raise ValueError("bad kind")
    if not isinstance(result.get("target"), str) or not _TARGET.match(result["target"]):
        raise ValueError("bad target")
    if result.get("status") not in ("ok", "pending", "failed"):
        raise ValueError("bad status")
    if result["status"] == "failed" and result.get("class") not in CLASSES:
        raise ValueError("bad class")
    if not isinstance(result.get("checks"), list):
        raise ValueError("bad checks")


def body_for(result: dict, run_url: str) -> str:
    kind, target, klass = result["kind"], result["target"], result["class"]
    rows = "\n".join(
        f"| {c['name']} | {'ok' if c['ok'] else 'FAIL'} | {c['detail']} |" for c in result["checks"]
    )
    lines = [
        f"The scheduled **{kind}** run for **{target}** did not publish.",
        f"Checked {result['checked_at']}, due {result['due_at']}.",
        "",
        f"Classification: **{klass}**: {EXPLAIN[klass]}.",
        "",
        "| Check | Result | Detail |",
        "| --- | --- | --- |",
        rows,
        "",
    ]
    if run_url:
        lines += [f"Workflow run: {run_url}", ""]
    lines += [
        "Opened automatically by `.github/workflows/run-watchdog.yml`. This text is a report, not "
        "proof: before acting, re-check with "
        f"`python3 scripts/verify_run.py --kind {kind} --target {target}` on a fresh checkout of main.",
        MARKER.format(kind=kind, target=target, klass=klass),
    ]
    return "\n".join(lines) + "\n"


def gh(args: list[str], gh_bin: str) -> str:
    done = subprocess.run([gh_bin, *args], text=True, capture_output=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def file_issue(result: dict, repo: str, run_url: str, gh_bin: str = "gh", dry_run: bool = False) -> str:
    validate(result)
    if result["status"] != "failed":
        return f"no issue needed (status {result['status']})"
    title = title_for(result["kind"], result["target"])
    open_issues = json.loads(gh(["issue", "list", "-R", repo, "--state", "open", "--label", "run-failure",
                                 "--limit", "100", "--json", "number,title"], gh_bin) or "[]")
    for issue in open_issues:
        if issue["title"] == title:
            return f"existing issue #{issue['number']} already tracks this failure"
    body = body_for(result, run_url)
    if dry_run:
        return f"DRY RUN would open: {title}\n{body}"
    for name, (color, desc) in LABELS.items():
        gh(["label", "create", name, "-R", repo, "--color", color, "--description", desc, "--force"], gh_bin)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(body)
        body_path = fh.name
    try:
        url = gh(["issue", "create", "-R", repo, "--title", title, "--body-file", body_path,
                  "--label", "bug", "--label", "run-failure", "--label", "auto-detected",
                  "--label", result["kind"]], gh_bin).strip()
    finally:
        Path(body_path).unlink(missing_ok=True)
    return f"opened {url}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--result", required=True, type=Path, help="JSON written by verify_run.py --json")
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = json.loads(args.result.read_text(encoding="utf-8"))
        print(file_issue(result, args.repo, args.run_url, os.environ.get("AIG_GH", "gh"), args.dry_run))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
