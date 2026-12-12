#!/usr/bin/env bash
# AIgregator weekly roundup (BUILD HALF) — no_agent cron wrapper.
# Installed copy: ~/.hermes/scripts/aigregator_weekly.sh; keep it byte-identical to this file.
#
# WHY THIS EXISTS: the Hermes cron agent loop drops the first tool call when the
# model emits leading text alongside finish_reason=tool_calls. The job then
# delivers its chatty preamble as the "final" answer and is marked completed.
# Observed on the weekly 2026-07-23 (W30) and again 2026-07-30 (W31), the second
# time AFTER the 4th stream guard was loaded — so the guard does not cover this
# variant. Both weeks had to be recovered by hand.
#
# The fix is structural, same as the daily digest: take the agent turn off the
# hot path. This script does branch guard + copilot build + STATUS parse with no
# LLM involved. The social tail (Buffer drafts, carousel, Obsidian sync) still
# needs an agent and runs as a SEPARATE cron job afterwards, reading the handoff
# file this script writes.
#
# CONTRACT (no_agent cron): stdout is delivered to the user verbatim. Empty
# stdout = silent. We print exactly one line on the happy path, or a FAIL line.
#
# SUCCESS MEANS PUBLISHED. On 2026-12-10 a run that stopped before its commit was
# reported as success because a fresh-looking file sat in the working tree, the
# social tail then linked a 404, and 255 stranded files blocked the next two
# dailies. "Fresh" now requires the roundup on origin/main, a clean tree and a
# passing scripts/verify_run.py --local; any failed run is quarantined so the
# shared tree is never left dirty for the next scheduled job.
set -uo pipefail

REPO="${AIG_REPO:-$HOME/projects/AIgregator}"
LOG="${AIG_LOG:-/tmp/aig-copilot-weekly.log}"
BRIEF="scripts/copilot_weekly_brief.md"
HANDOFF="${AIG_HANDOFF:-/tmp/aig-weekly-handoff.json}"
PYTHON="${AIG_PYTHON:-$REPO/.venv/bin/python}"
COPILOT="${AIG_COPILOT:-copilot}"

emit() { printf '%s\n' "$1"; }

# Handoff for the social-tail agent job. Always written, even on failure, so the
# tail job can read a definitive verdict instead of guessing from the repo.
# The detail is free text (it can carry model output), so strip what would break the JSON.
write_handoff() {
  local detail
  detail="$(printf '%s' "$4" | tr -d '"\\' | tr '\n\t\r' '   ' | cut -c1-400)"
  printf '{"status":"%s","slug":"%s","url":"%s","written_at":"%s","detail":"%s"}\n' \
    "$1" "$2" "$3" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$detail" > "$HANDOFF"
}

SLUG="${AIG_SLUG:-$(date -u +%G-W%V)}"
URL="https://aigregator.news/weekly/${SLUG}.html"

# A failed run must not leave the shared tree dirty: every scheduled job refuses to start on a
# dirty tree. Only called after the clean-tree guard below has passed, so anything dirty was made
# by this run. Nothing is deleted: dirt goes to a named stash and unpushed commits to a named
# branch, then main is put back on origin/main.
QUARANTINE_NOTE=""
quarantine() {
  local label="$1" stamp ahead
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
    if git stash push -u -m "aig-quarantine ${label} ${stamp}" >/dev/null 2>&1; then
      QUARANTINE_NOTE=" Uncommitted work from the failed run is preserved in 'git stash list' as 'aig-quarantine ${label} ${stamp}'."
    else
      QUARANTINE_NOTE=" WARNING: could not stash the failed run's changes; the tree is still dirty."
    fi
  fi
  [ "$(git branch --show-current 2>/dev/null)" = "main" ] || git checkout -q main >/dev/null 2>&1
  git fetch -q origin >/dev/null 2>&1
  ahead="$(git rev-list --count origin/main..HEAD 2>/dev/null)"
  if [ "${ahead:-0}" -gt 0 ] 2>/dev/null; then
    if git branch "quarantine/${label}-${stamp}" HEAD >/dev/null 2>&1 && git reset -q --hard origin/main >/dev/null 2>&1; then
      QUARANTINE_NOTE="${QUARANTINE_NOTE} ${ahead} unpushed commit(s) preserved on branch quarantine/${label}-${stamp}."
    else
      QUARANTINE_NOTE="${QUARANTINE_NOTE} WARNING: ${ahead} unpushed commit(s) are still on local main."
    fi
  fi
}

# Guard failures happen BEFORE copilot runs: a dirty tree then is someone else's work and is
# never touched.
fail() {
  write_handoff "FAIL" "$SLUG" "$URL" "$1"
  emit "⚠️ **AIgregator weekly FAIL** :: $1"
  exit 0
}

# Failures after copilot ran. quarantine has already put the tree back on origin/main, so this
# only reports (and says where the preserved work went).
fail_run() {
  fail "$1.${QUARANTINE_NOTE}"
}

cd "$REPO" 2>/dev/null || fail "cannot cd $REPO"

# --- 1. Branch guard: clean main, GitHub Pages serves main only -------------
git checkout main >/dev/null 2>&1 || fail "git checkout main failed"
git pull --ff-only origin main >/dev/null 2>&1 || fail "git pull --ff-only failed"
[ -z "$(git status --porcelain)" ] || fail "repo not on clean main (dirty tree)"
[ -f "$BRIEF" ] || fail "missing $BRIEF on main"

# --- 2. Already shipped? ----------------------------------------------------
# If this week's markdown is already on main, a prior run (or a manual recovery)
# got there first. Hand off as SKIP so the social tail can still decide whether
# its own drafts are missing, but do not rebuild.
if [ -f "weekly/${SLUG}.md" ]; then
  write_handoff "SKIP" "$SLUG" "$URL" "weekly/${SLUG}.md already on main"
  emit "🗞️ **AIgregator weekly** :: ${SLUG} already existed, nothing rebuilt. ${URL}"
  exit 0
fi

# --- 3. Launch copilot to write + build + commit the roundup ----------------
timeout 3600 "$COPILOT" -p "Read scripts/copilot_weekly_brief.md in this repository and execute every step in it exactly as written. It is your complete task spec for generating, building, and committing this week's AIgregator weekly roundup. End with the single STATUS line it specifies." \
  --model gpt-6.1-terra --effort medium \
  --allow-all-tools --allow-all-paths --no-color \
  > "$LOG" 2>&1
COPILOT_EC=$?

# --- 4. Parse the LAST STATUS line copilot printed --------------------------
STATUS_LINE="$(grep -a '^STATUS:' "$LOG" 2>/dev/null | tail -1)"

# --- 4b. Put the shared tree back on origin/main BEFORE judging anything -----
# Whatever the run left behind (a failed build, a half-written page, a local-only commit) is
# preserved and removed from the shared tree, so the checks below judge exactly what is PUBLISHED
# and the next scheduled job finds a clean main even when this one failed or succeeded messily.
quarantine weekly

# --- Published helper: the artifact must be REAL and PUSHED -----------------
# Trust the artifact over the status string, but only if it is real: present, substantial,
# recently written, rendered, on origin/main, with nothing left uncommitted, and passing the
# repository's own checker. A stale, half-written or unpushed file must never mask a failure.
weekly_is_fresh() {
  local f="$REPO/weekly/${SLUG}.md" sz mtime now
  [ -f "$f" ] || return 1
  sz=$(wc -c < "$f" 2>/dev/null || echo 0)
  [ "$sz" -ge 4096 ] || return 1
  mtime=$(stat -c %Y "$f" 2>/dev/null || echo 0)
  now=$(date -u +%s)
  [ $((now - mtime)) -le 7200 ] || return 1
  # HTML must have been rendered too, or build.py never ran.
  [ -f "$REPO/docs/weekly/${SLUG}.html" ] || return 1
  return 0
}

weekly_is_published() {
  weekly_is_fresh || return 1
  git fetch -q origin >/dev/null 2>&1 || return 1
  git cat-file -e "origin/main:weekly/${SLUG}.md" 2>/dev/null || return 1
  git cat-file -e "origin/main:docs/weekly/${SLUG}.html" 2>/dev/null || return 1
  [ -z "$(git status --porcelain)" ] || return 1
  "$PYTHON" "$REPO/scripts/verify_run.py" --kind weekly --target "$SLUG" --local >>"$LOG" 2>&1 || return 1
  return 0
}

if [ -z "$STATUS_LINE" ]; then
  if [ "$COPILOT_EC" -eq 124 ]; then
    fail_run "copilot timed out after 3600s, no STATUS line (see $LOG)"
  else
    fail_run "copilot produced no STATUS line (exit $COPILOT_EC, see $LOG)"
  fi
fi

# --- Provenance gate self-test ---------------------------------------------
# The weekly roundup now depends on scripts/weekly_ledger.py to tell a story
# first reported this week from one being re-reported for the ninth time
# (the W34 "Anthropic shipped Claude Opus 5" failure). If that gate silently
# breaks, the roundup goes back to laundering stale news and nothing else
# would notice. Run the sabotage harness on every weekly build and report it
# inline, so a green ping is evidence rather than decoration.
#
# Deliberately runs AFTER the build: a gate that passes on a run that produced
# no artifact tells us nothing useful. Never blocks publication; the roundup is
# already committed by this point and a failing self-test is information for
# Brian, not a reason to withhold a built page.
gate_report() {
  local out ec
  out="$(cd "$REPO" && source .venv/bin/activate 2>/dev/null && \
         timeout 120 python scripts/test_weekly_gate.py --compact 2>&1)"
  ec=$?
  if [ -z "$out" ]; then
    printf '⚠️ Weekly gate: harness produced NO output (exit %s). It may be broken.\n' "$ec"
  else
    printf '%s\n' "$out"
  fi
  if [ "$ec" -ne 0 ]; then
    printf 'Gate exit %s. Roundup shipped anyway; verify before trusting its freshness claims.\n' "$ec"
  fi
}

case "$STATUS_LINE" in
  "STATUS: OK "*)
    if weekly_is_published; then
      write_handoff "OK" "$SLUG" "$URL" "built and pushed"
      printf '🗞️ **AIgregator weekly roundup** :: %s\n' "$SLUG"
      printf '%s\n' "$URL"
      gate_report
      printf 'Social tail (carousel + Buffer drafts) runs next.\n'
      [ -z "$QUARANTINE_NOTE" ] || printf 'Note:%s\n' "$QUARANTINE_NOTE"
    else
      fail_run "STATUS said OK but weekly/${SLUG}.md is not published (missing, stale, too small, not on origin/main, or the tree is dirty). Verify ${URL}"
    fi
    ;;
  "STATUS: SKIP "*)
    write_handoff "SKIP" "$SLUG" "$URL" "copilot reported already exists"
    emit "🗞️ **AIgregator weekly** :: ${SLUG} already existed, nothing rebuilt. ${URL}"
    ;;
  "STATUS: FAIL "*)
    # copilot said FAIL. Only override to success if the roundup is genuinely PUBLISHED
    # (a parallel run shipped it); a fresh-looking but unpushed file is not published.
    if weekly_is_published; then
      write_handoff "OK" "$SLUG" "$URL" "copilot said FAIL but the roundup is published"
      printf '🗞️ **AIgregator weekly roundup** :: %s\n' "$SLUG"
      printf '%s\n' "$URL"
      printf 'Note: copilot reported a failure but the roundup is on origin/main. Worth a look at %s\n' "$LOG"
    else
      fail_run "${STATUS_LINE#STATUS: FAIL }"
    fi
    ;;
  *)
    fail_run "unrecognized copilot status ($STATUS_LINE). Check $LOG"
    ;;
esac
exit 0
