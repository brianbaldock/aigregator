#!/usr/bin/env bash
# Staged no_agent daily wrapper. This file is not installed by the repository.
set -uo pipefail

REPO="${AIG_REPO:-$HOME/projects/AIgregator}"
LOG="${AIG_LOG:-/tmp/aig-copilot-digest.log}"
BRIEF="scripts/copilot_digest_brief.md"
PYTHON="${AIG_PYTHON:-$REPO/.venv/bin/python}"
COPILOT="${AIG_COPILOT:-copilot}"
TODAY_UTC="$(date -u +%Y-%m-%d)"
DIGEST_URL="https://aigregator.news/digests/${TODAY_UTC}.html"

emit() { printf '%s\n' "$1"; }

# After a FAILED run the shared tree must not be left dirty: the next scheduled run refuses to
# start on a dirty tree, so one failed run used to cost the next one too (the 2026-12-10 weekly
# stranded 255 files and the 12-11 and 12-12 dailies never ran). Only called after the clean-tree
# guard below has passed, so anything dirty was made by this run. Nothing is deleted: dirt goes
# to a named stash and unpushed commits to a named branch, then main is put back on origin/main.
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

cd "$REPO" 2>/dev/null || { emit "FAIL: cannot cd $REPO"; exit 0; }
if ! git checkout main >/dev/null 2>&1 || ! git pull --ff-only origin main >/dev/null 2>&1; then
  emit "FAIL: cannot update main"; exit 0
fi
if [ -n "$(git status --porcelain)" ] || [ ! -f "$BRIEF" ]; then
  emit "FAIL: main is dirty or missing $BRIEF"; exit 0
fi

timeout 3600 "$COPILOT" -p "Read the file scripts/copilot_digest_brief.md in this repository and execute every phase in it exactly as written. End with the single STATUS line it specifies." \
  --model gpt-6-sol --effort medium --allow-all-tools --allow-all-paths --no-color >"$LOG" 2>&1
COPILOT_EC=$?
STATUS_MATCHES="$(grep -ac '^STATUS:' "$LOG" 2>/dev/null)" || STATUS_MATCHES=0
STATUS_LINE="$(grep -a '^STATUS:' "$LOG" 2>/dev/null | tail -1)"

# Put the shared tree back on origin/main BEFORE judging anything. Whatever the run left behind
# (a failed build, half-written pages, a local-only commit) is preserved and removed from the
# shared tree, so the checks below judge exactly what is PUBLISHED and the next scheduled job
# finds a clean main even when this one failed or succeeded messily.
quarantine daily

if [ "$COPILOT_EC" -ne 0 ] || [ "$STATUS_MATCHES" -ne 1 ] || [[ "$STATUS_LINE" != "STATUS: OK "* ]]; then
  emit "⚠️ **AIgregator FAIL** :: copilot did not report one successful STATUS (exit $COPILOT_EC; see $LOG).${QUARANTINE_NOTE}"
  exit 0
fi

validation=( "$PYTHON" "$REPO/scripts/validate_digest.py" --date "$TODAY_UTC" --digest "$REPO/digests/${TODAY_UTC}.md" --docs "$REPO/docs" )
if [ -n "${AIG_RUN_DIR:-}" ]; then
  validation+=(--run-dir "$AIG_RUN_DIR")
fi
if ! "${validation[@]}" >>"$LOG" 2>&1; then
  emit "⚠️ **AIgregator FAIL** :: local digest validation failed.${QUARANTINE_NOTE}"
  exit 0
fi
if ! "$PYTHON" "$REPO/scripts/verify_publication.py" --date "$TODAY_UTC" --docs "$REPO/docs" >>"$LOG" 2>&1; then
  emit "⚠️ **AIgregator FAIL** :: published artifacts did not verify.${QUARANTINE_NOTE}"
  exit 0
fi

printf '📰 **AIgregator updated** :: %s\n' "$TODAY_UTC"
printf 'Fresh dispatch is live. %s\n' "$DIGEST_URL"
[ -z "$QUARANTINE_NOTE" ] || printf 'Note:%s\n' "$QUARANTINE_NOTE"
