#!/usr/bin/env bash
# One-time setup for the continuous build loop, then starts it.
# Run from the repo root:   bash setup_loop.sh
# Close every Claude Code window before running it.
set -euo pipefail

[ -f docs/BUILD_QUEUE.md ] && [ -f .claude/commands/build.md ] || { echo "Run this from the tender-copilot repo root."; exit 1; }
read -r -p "Have you closed every Claude Code window (VS Code panel and terminal)? [y/N] " ok
[ "$ok" = "y" ] || { echo "Close them first, then run this again."; exit 1; }
command -v claude >/dev/null || { echo "The claude CLI is not on PATH."; exit 1; }

echo "== 1. Remove the deny rule on evals/datasets"
python3 - <<'EOF'
import json
p = ".claude/settings.json"
s = json.load(open(p))
s["permissions"]["deny"] = [r for r in s["permissions"]["deny"] if "evals/datasets" not in r]
json.dump(s, open(p, "w"), indent=2)
open(p, "a").write("\n")
print("   deny rules now:", s["permissions"]["deny"])
EOF

echo "== 2. Install scripts/run_queue.sh"
mkdir -p scripts data
cat > scripts/run_queue.sh <<'RUNQ'
#!/usr/bin/env bash
# Runs the build queue one entry at a time, each in a fresh Claude Code session.
# Waits out Claude Pro usage limits, pushes after every entry that made commits,
# and stops with a Mac notification at a hard stop or repeated failure.
# Usage (repo root):  caffeinate -dims scripts/run_queue.sh      Stop: Ctrl+C
set -u
cd "$(dirname "$0")/.." || exit 1

QUEUE=docs/BUILD_QUEUE.md
LOG=data/run_queue.log
LOCKDIR=.claude/run_queue.lockdir
WAIT_LIMIT=3600*5      # after a usage limit: wait 300 min, then try again
WAIT_SKIP=1800       # when every todo entry is waiting for a "Not before" time
WAIT_ERROR=300
MAX_ERRORS=3
MAX_IDLE=3
PROMPT='Run the build workflow defined in .claude/commands/build.md with the argument "one": run exactly one queue entry, then stop.'

notify() {
  echo "$(date '+%F %T') $1" | tee -a "$LOG"
  osascript -e "display notification \"$1\" with title \"Tender Copilot build\"" 2>/dev/null || true
}

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "Another run_queue.sh is running ($LOCKDIR exists). Remove it only if none is." >&2
  exit 1
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

errors=0; idle=0
while grep -qE '^## [0-9]+[a-z]?\..*— todo' "$QUEUE"; do
  before=$(git rev-parse HEAD)
  rm -f .claude/build.lock
  echo "$(date '+%F %T') starting one entry" >> "$LOG"

  out=$(claude -p "$PROMPT" --model sonnet --permission-mode acceptEdits 2>&1)
  code=$?
  printf '%s\n' "$out" >> "$LOG"

  if printf '%s' "$out" | grep -qiE 'usage limit|limit reached|rate limit|resets at|try again later'; then
    notify "Claude Pro limit reached; waiting $((WAIT_LIMIT / 60)) min"
    sleep "$WAIT_LIMIT"; continue
  fi
  if printf '%s' "$out" | grep -q 'HARD STOP'; then
    git push -q origin main 2>>"$LOG" || true
    notify "Hard stop: Arthur is needed. See $LOG"
    exit 0
  fi
  if printf '%s' "$out" | grep -q 'WAITING:'; then
    notify "All remaining entries wait for a later time; sleeping $((WAIT_SKIP / 60)) min"
    sleep "$WAIT_SKIP"; continue
  fi
  if [ "$code" -ne 0 ]; then
    errors=$((errors + 1))
    [ "$errors" -ge "$MAX_ERRORS" ] && { notify "Stopped after $MAX_ERRORS errors in a row. See $LOG"; exit 1; }
    sleep "$WAIT_ERROR"; continue
  fi
  errors=0

  if [ "$(git rev-parse HEAD)" = "$before" ]; then
    idle=$((idle + 1))
    [ "$idle" -ge "$MAX_IDLE" ] && { notify "No new commit in $MAX_IDLE runs; stopping. See $LOG"; exit 1; }
  else
    idle=0
    git push -q origin main 2>>"$LOG" && echo "$(date '+%F %T') pushed" >> "$LOG" || notify "Push failed; the loop continues. See $LOG"
  fi
done

notify "Queue finished: no entries left marked todo"
RUNQ
chmod +x scripts/run_queue.sh
for line in "data/run_queue.log" ".claude/run_queue.lockdir/"; do
  grep -qxF "$line" .gitignore || echo "$line" >> .gitignore
done

echo "== 3. Write the new queue entries"
cat > docs/queue-entries-30nov.md <<'QUEUE'
## 10. Cleanup of low findings — todo
Plan: docs/BUILD_LOG.md open items.
Approvals: one batch of the low findings across M4–M6, S1–S5, P1–P12, B7, M1–M4 that need no decision; add page_kind to ReviewedDocument (schema change approved) and pass it to render_markdown; update ARCHITECTURE.md 2.5 and 7 and the CLAUDE.md layout line for kb/; delete or replace docs/NEXT.md. No live calls.

## 12. Database — todo
Plan: docs/plans/database.md B0–B10 (B7 already built).
Needs: DATABASE_URL in .env (blocked until present).
Approvals: dependencies sqlalchemy 2.1.6, psycopg[binary] 3.3.6, pgvector 0.5.1; no alembic, no testcontainers. Local Postgres 16 with pgvector installed by Arthur via Homebrew. CI uses a Postgres service container. Section 2 decisions by the decider.

## 8. Silver labels — todo
Not before: Wed 2 Dec 2026 12:00 (Claude Pro weekly reset).
Approvals: the labeler drafts silver-opus labels from snapshot documents only: relevance (screening) for all 20 tenders, drafted on Sonnet; knock-outs and key dates for 8 tenders spread over CPV groups 72, 79 and 48 (including 427081), and 30 retrieval questions over those 8, on Opus. The decider spot-checks 10 random rows per file without reading pipeline output and records agreement; below 80 %, one revision. No model calls through the gateway.

## 9. First full eval run — todo
Depends on: 8.
Approvals: `make evals MAX_COST=25` on the snapshot with KB (entry 7), all suites that have labels; Haiku stage 1, Sonnet stage 2; extraction cache reused where inputs match. Results file committed under evals/results/. Report per suite with Wilson intervals, cost per tender, and the min_knockout_recall gate (E1, 0.90). The decider confirms or changes E1 from this run. Reviewer on Opus.

## 11. Measured improvement: extract_map_v2 — todo
Depends on: 9.
Approvals: the decider writes the step into docs/plans/pipeline.md as P15 first. New prompt file prompts/extract_map_v2.md (v1 stays) with shorter outputs. Eval extraction on the same 5 tenders with v1 (cached) and v2, live, at most USD 6. Keep v2 only if extraction recall does not drop by more than its Wilson interval; record tokens, cost and recall before and after in DECISIONS.md.

## 13. Daily job, indexing and the automated fetcher — todo
Depends on: 12.
Plans: docs/plans/pipeline.md P13–P14, docs/plans/search.md S6–S8 (lexical), docs/plans/documents.md D1–D10.
Approvals: network to TenderNed and TED only, anonymous, 2 s apart; one live `make ingest` run limited to 5 new tenders, with DAILY_STAGE2_CAP_USD=5 and DAILY_STAGE2_MAX_TENDERS=3 (Q12 interim). D8 cancellations via isVroegtijdigBeeindigd / isGegund. If time is short, the decider may defer D1–D10 and keep the manual snapshot (an accepted limit).

## 14. Model comparison — todo
Depends on: 9.
Needs: MISTRAL_API_KEY in .env (blocked until present).
Approvals: the decider writes the run plan first. Compare stage 2 on Sonnet against Mistral (already in llm/providers) on the same 10 tenders, at most USD 8, with a Mistral price row with source and date. Report quality, cost and latency per model. OpenAI is out of scope for v1.

## 15. Plans for UI, CRM and deployment — todo
Approvals: the decider (Opus, plan mode) writes docs/plans/ui.md (Streamlit inbox, memo view with citations, approve/reject writing an approvals row, chat), docs/plans/crm.md (crm/hubspot.py, idempotent, only after an approved row, sandbox account) and docs/plans/deploy.md (one Hetzner VM, Docker compose, Postgres, BGE-M3 embeddings index, HTTPS via Caddy, secrets from .env, daily job by cron, backups). No code.

## 16. Streamlit UI — todo
Depends on: 12, 15.
Approvals: dependency streamlit (newest at least 14 days old). No contact data in the UI except through the contacts view for an approved memo. Tests for the approval write path.

## 17. HubSpot — todo
Depends on: 16.
Needs: HUBSPOT_TOKEN in .env (blocked until present).
Approvals: private-app token from a free developer or sandbox account. One live test: one approved memo creates one deal, a second run creates none. Reviewer on Opus.

## 18. Deployment and hybrid search — todo
Depends on: 12, 15.
Needs: DEPLOY_HOST, DEPLOY_SSH_KEY and DEPLOY_DOMAIN in .env (blocked until present).
Approvals: Dockerfile to `uv sync --frozen`, copying prompts/, kb/ and COMPANY.md; image build in CI. Deploy to the VM. On the VM: install the embed extra, build the BGE-M3 index for the snapshot, run the retrieval eval in hybrid mode and compare with lexical (SD7); record the result. Reviewer on Opus.

## 19. README and write-up — todo
Depends on: 9.
Approvals: README with what it does, architecture diagram, how to run, measured results (eval tables, cost per tender, the matching redesign 4.88 → 0.36 USD, extract_map_v2, hybrid vs lexical, model comparison), limits (manual snapshot, silver labels with agreement rates, Arthur-proxy decisions, KB fitted for 3 items of 427081, redaction limits), PyMuPDF AGPL note, GDPR section (contacts table, redaction, retention, payload logging off), EU AI Act section (risk class, human approval before CRM, transparency), and how it was built (builder, reviewer, decider loop). Update docs/STATUS.md to final. Rerun after 11, 14 and 18 if they finish later.

## 20. STOP — Arthur: demo video, CV, final push
QUEUE

echo "== 4. Commit the deterministic part"
git add .claude/settings.json scripts/run_queue.sh .gitignore docs/queue-entries-30nov.md
git commit -q -m "Prepare the continuous build loop" && echo "   committed"

echo "== 5. One Claude session applies the rule changes (Sonnet)"
claude -p "$(cat <<'PROMPT'
Apply these changes exactly, then commit them as "Run the queue back to back within Pro limits" and record them in docs/DECISIONS.md as AP8 and AP9 (Arthur, 30 Nov 2026). Do not run any queue entry.

1. .claude/agents/reviewer.md: model sonnet, effort high. decider.md and labeler.md stay opus; builder.md stays sonnet.

2. .claude/commands/build.md, add:
   - Argument "one": run exactly one queue entry, then stop.
   - Picking the entry: the first entry marked "— todo" in file order whose "Depends on:" entries are all done, whose "Not before:" time has passed, and whose "Needs:" items are present. An entry whose Needs item is missing is marked "— blocked (<missing item>)" and skipped. At the start of every run, re-check blocked entries and set them back to todo when the item is now present. Check .env items by name only (grep for the variable name); never print or read their values.
   - If no entry can run now only because of "Not before:" or "Depends on:", print a line starting "WAITING:" with the earliest time, and stop.
   - When the loop must stop for Arthur (a decider ESCALATE or a hard stop), print a line starting "HARD STOP:" with the reason, and stop.
   - When an entry says "Reviewer on Opus", call the reviewer with model opus for that entry.
   - Commit at the end of each entry as before. Never push (scripts/run_queue.sh pushes).

3. docs/BUILD_QUEUE.md: append the entries from docs/queue-entries-30nov.md after entry 7, in the order they appear there (10, 12, 8, 9, 11, 13 to 20), then delete docs/queue-entries-30nov.md. Keep entries 6b, 6c and 7 as they are; set 6b from blocked back to todo, because the deny rule on evals/datasets is removed.

4. Budget in docs/BUILD_QUEUE.md: total USD 60 of API credit from 27 Nov (spend so far counts); per-run cap USD 5 unless the entry states more (9, 11, 14).

Run make lint before committing.
PROMPT
)" --model sonnet --permission-mode acceptEdits

echo "== 6. Push and start the loop"
git push -q origin main && echo "   pushed"
echo "   Starting the loop. Leave this terminal open; Ctrl+C stops it."
exec caffeinate -dims scripts/run_queue.sh
