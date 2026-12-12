#!/usr/bin/env python3
"""Did a scheduled run actually publish?  Stdlib-only and read-only.

Judges by artifacts, never by a wrapper's status string (a wrapper once reported a weekly
roundup as published while its page was a 404):

  daily   digests/<date>.md exists, docs/digests/<date>.html is built, and the five public
          surfaces are live and byte-identical to the checked-out docs (verify_publication).
  weekly  weekly/<slug>.md exists, docs/weekly/<slug>.html is built, and the live roundup
          page and the live weekly index are byte-identical to the checked-out docs.

Run it from a checkout of the ref you want judged: the watchdog workflow runs it on main, and
the weekly brief and wrapper run it with --local on the working tree before reporting OK.

Exit 0: healthy, or not yet due.  Exit 1: failed.  Exit 2: usage error.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import site_config  # noqa: E402  (stdlib-only; the same module the publication verifier reads)
import verify_publication  # noqa: E402

# Scheduled start times of the Hermes cron jobs, in UTC.
DAILY_RUN_UTC = dtime(14, 0)    # job 3853defd3888
WEEKLY_RUN_UTC = dtime(22, 0)   # job 2d01767d8382, Thursdays
# A failing check inside the grace window reports "pending", not "failed". Healthy daily runs
# take 6 to 9 minutes, so these are deliberately generous; they only matter for manual runs,
# because the watchdog schedule fires well after them.
DAILY_GRACE = timedelta(minutes=45)
WEEKLY_GRACE = timedelta(minutes=60)

_SLUG = re.compile(r"^(\d{4})-W(\d{2})$")
FAIL_CLASSES = ("not-committed", "not-built", "not-live")
CLASS_OF_CHECK = {"source committed": "not-committed", "page built": "not-built",
                  "rendered title": "not-built", "live surfaces": "not-live"}


def parse_target(kind: str, target: str | None, now: datetime) -> str:
    """Validate the edition date or ISO-week slug; default to the current one."""
    if kind == "daily":
        if not target:
            return now.date().isoformat()
        try:
            return verify_publication._edition(target)
        except argparse.ArgumentTypeError as exc:
            # Not a ValueError, so it would escape main() as a traceback with exit 1, which
            # the workflow reads as "the run failed" and answers with a bogus issue.
            raise ValueError(str(exc)) from exc
    if not target:
        return now.strftime("%G-W%V")
    m = _SLUG.match(target)
    if not m:
        raise ValueError("weekly target must look like 2026-W50")
    try:
        date.fromisocalendar(int(m.group(1)), int(m.group(2)), 4)
    except ValueError as exc:
        raise ValueError(f"not a real ISO week: {target}") from exc
    return target


def due_at(kind: str, target: str) -> datetime:
    if kind == "daily":
        return datetime.combine(date.fromisoformat(target), DAILY_RUN_UTC, tzinfo=timezone.utc) + DAILY_GRACE
    m = _SLUG.match(target)
    if not m:
        raise ValueError("weekly target must look like 2026-W50")
    year, week = m.groups()
    thursday = date.fromisocalendar(int(year), int(week), 4)
    return datetime.combine(thursday, WEEKLY_RUN_UTC, tzinfo=timezone.utc) + WEEKLY_GRACE


def _clean(text: object, limit: int = 220) -> str:
    """Single-line, markup-neutral text; details end up in a public issue body."""
    out = re.sub(r"[\x00-\x1f\x7f`<>|]", " ", str(text))
    return re.sub(r"\s+", " ", out).strip()[:limit]


def _file_check(name: str, path: Path) -> dict:
    try:
        size = path.stat().st_size
    except OSError:
        return {"name": name, "ok": False, "detail": f"missing: {path.as_posix()}"}
    if size == 0:
        return {"name": name, "ok": False, "detail": f"empty: {path.as_posix()}"}
    return {"name": name, "ok": True, "detail": f"{path.as_posix()} ({size} bytes)"}


def _compare_live(pairs, *, timeout: float, retries: int, delay: float) -> dict:
    """Every (route, built file) pair must be live and byte-identical."""
    origin = site_config.SITE_URL.rstrip("/")
    bad, identical = [], 0
    for route, path in pairs:
        try:
            expected = path.read_bytes()
        except OSError as exc:
            bad.append(f"{route}: cannot read built file ({_clean(exc, 60)})")
            continue
        last = "no attempt"
        for attempt in range(retries):
            try:
                if verify_publication._fetch(origin + route, timeout) == expected:
                    identical += 1
                    last = ""
                    break
                last = "live bytes differ from the build"
            except (HTTPError, URLError, OSError, ValueError) as exc:
                last = _clean(exc, 80)
            if attempt + 1 < retries:
                time.sleep(delay)
        if last:
            bad.append(f"{route}: {last}")
    detail = f"{identical}/{len(pairs)} surfaces identical" + (f"; {'; '.join(bad[:3])}" if bad else "")
    return {"name": "live surfaces", "ok": not bad, "detail": _clean(detail, 400)}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _rendered_title_check(repo: Path, slug: str) -> dict:
    """The roundup's own title must appear in its rendered page, as TEXT.

    A 2026-12-10 build was abandoned because step 7 of the weekly brief became an exact
    `<h1>TITLE</h1>` grep. The renderer emits `<h1 id="..">TITLE <a class="permalink">..</a></h1>`
    (plus a second, site-name h1), so no exact-tag grep can ever match. Strip tags and entities
    and compare the words instead.
    """
    try:
        lines = (repo / "weekly" / f"{slug}.md").read_text(encoding="utf-8").splitlines()
        title = next((line[2:] for line in lines if line.startswith("# ")), "")
        title = _plain(re.sub(r"[*_`]", "", title))
        page = (repo / "docs" / "weekly" / f"{slug}.html").read_text(encoding="utf-8")
    except OSError as exc:
        return {"name": "rendered title", "ok": False, "detail": f"cannot read: {_clean(exc, 80)}"}
    if not title:
        return {"name": "rendered title", "ok": False, "detail": "weekly markdown has no '# ' title line"}
    if title not in _plain(re.sub(r"<[^>]+>", " ", page)):
        return {"name": "rendered title", "ok": False, "detail": f"title not found in the rendered page: {_clean(title, 120)}"}
    return {"name": "rendered title", "ok": True, "detail": _clean(title, 120)}


def run_checks(kind: str, target: str, repo: Path, *, timeout: float, retries: int, delay: float,
               live: bool = True) -> list[dict]:
    """Ordered checks; stops at the first failure because later ones depend on it."""
    docs = repo / "docs"
    if kind == "daily":
        steps = [
            lambda: _file_check("source committed", repo / "digests" / f"{target}.md"),
            lambda: _file_check("page built", docs / "digests" / f"{target}.html"),
        ]
        if live:
            steps.append(lambda: _daily_live(docs, target, timeout=timeout, retries=retries, delay=delay))
    else:
        pairs = [(f"/weekly/{target}.html", docs / "weekly" / f"{target}.html"),
                 ("/weekly/", docs / "weekly" / "index.html")]
        steps = [
            lambda: _file_check("source committed", repo / "weekly" / f"{target}.md"),
            lambda: _file_check("page built", docs / "weekly" / f"{target}.html"),
            lambda: _rendered_title_check(repo, target),
        ]
        if live:
            steps.append(lambda: _compare_live(pairs, timeout=timeout, retries=retries, delay=delay))
    results = []
    for step in steps:
        outcome = step()
        results.append(outcome)
        if not outcome["ok"]:
            break
    return results


def _daily_live(docs: Path, target: str, *, timeout: float, retries: int, delay: float) -> dict:
    rows, failures = verify_publication.verify(docs, target, timeout=timeout, retries=retries, delay=delay)
    identical = sum(1 for row in rows if row[4])
    ok = not failures and len(rows) == 5
    detail = f"{identical}/5 surfaces identical" + (f"; {'; '.join(failures[:3])}" if failures else "")
    return {"name": "live surfaces", "ok": ok, "detail": _clean(detail, 400)}


def evaluate(kind: str, target: str | None, repo: Path, now: datetime, *, timeout: float = 10,
             retries: int = 6, delay: float = 20, local: bool = False) -> dict:
    """`local` is the pre-push gate: artifacts on disk only, and a failure is always a failure
    (there is no grace window for something the caller is about to publish)."""
    target = parse_target(kind, target, now)
    due = due_at(kind, target)
    checks = run_checks(kind, target, repo, timeout=timeout, retries=retries, delay=delay, live=not local)
    failed = next((c for c in checks if not c["ok"]), None)
    if failed is None:
        status, klass = "ok", "ok"
    elif now < due and not local:
        status, klass = "pending", "pending"
    else:
        status = "failed"
        klass = CLASS_OF_CHECK.get(failed["name"], "not-live")
    return {"kind": kind, "target": target, "status": status, "class": klass, "local": local,
            "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "due_at": due.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "checks": checks}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify a scheduled run published, by artifact.")
    ap.add_argument("--kind", required=True, choices=("daily", "weekly"))
    ap.add_argument("--target", help="YYYY-MM-DD (daily) or YYYY-Www (weekly); default is the current one")
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--now", help="ISO UTC timestamp override, for tests and dry runs")
    ap.add_argument("--timeout", type=float, default=10)
    ap.add_argument("--retries", type=int, default=6)
    ap.add_argument("--delay", type=float, default=20)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--local", action="store_true",
                    help="pre-push gate: check artifacts on disk only (no live fetch, no grace window)")
    args = ap.parse_args(argv)
    if args.timeout <= 0 or args.retries < 1 or args.delay < 0:
        ap.error("--timeout must be positive, --retries at least 1, --delay nonnegative")
    try:
        now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")).astimezone(timezone.utc)
               if args.now else datetime.now(timezone.utc))
        result = evaluate(args.kind, args.target, args.repo, now, local=args.local,
                          timeout=args.timeout, retries=args.retries, delay=args.delay)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{result['kind']} {result['target']}: {result['status']} ({result['class']})")
        for check in result["checks"]:
            print(f"  [{'ok' if check['ok'] else 'FAIL'}] {check['name']}: {check['detail']}")
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
