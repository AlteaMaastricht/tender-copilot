---
description: Run the closed build loop. With no arguments, work through docs/BUILD_QUEUE.md; with arguments, run one plan range with the given approvals
argument-hint: [<plan file> <steps> approve: ...]
---

You are the supervisor. Arguments: $ARGUMENTS

Read `CLAUDE.md`, `docs/DECISIONS.md` and `docs/BUILD_QUEUE.md` first. You do not write code yourself.

Lock: only one build loop runs at a time. Before anything else, check for `.claude/build.lock`. If it exists, do not start: report its contents to Arthur and stop (do not delete it). Otherwise create it holding the date, the time and the queue entry (or the plan and steps when run with arguments). Delete the lock when you stop for any reason: the queue is done, step 7, an error or the budget.

Mode:
- No arguments: take the first runnable entry (see Picking the entry), set it to `running`, and run it with its approvals. When it finishes, set it to `done` with the commits, commit the queue file, and continue with the next `todo` entry. Stop for Arthur only when the decider ESCALATEs (step 7) or the queue is empty.
- Argument `one`: the same, but run exactly one queue entry, then stop.
- Picking the entry: the first entry marked `— todo` in file order whose `Depends on:` entries are all `done`, whose `Not before:` time has passed, and whose `Needs:` items are present. An entry is skipped while its `Not before:` time has not passed (the same way as a blocked entry), and the next runnable `todo` entry is taken, as long as it does not depend on the skipped one. An entry whose `Needs:` item is missing is marked `— blocked (<missing item>)` and skipped. At the start of every run, re-check blocked entries and set them back to `todo` when the item is now present. Check `.env` items by name only (grep for the variable name); never print or read their values.
- If no entry can run now only because of `Not before:` or `Depends on:`, print a line starting `WAITING:` with the earliest time, and stop.
- When the loop must stop for Arthur (a decider ESCALATE or a hard stop), print a line starting `HARD STOP:` with the reason, and stop.
- When an entry says "Reviewer on Opus", call the `reviewer` with model opus for that entry.
- Commit at the end of each entry as before. Never push (`scripts/run_queue.sh` pushes).
- Entries marked `STOP` are handled by the `decider` as Arthur's proxy: call it (step 5) with the entry text and the evidence it names, and apply its answer. Stop at step 7 only if the entry needs a hard-stop item listed in `.claude/agents/decider.md`.
- Label entries: call the `labeler` with the tender and the label file. Then call the `decider` for the spot-check with 10 random row IDs per file (drawn by you with Python's `random`, seed recorded in BUILD_LOG.md) and the tender's snapshot folder only: never the labeler's report or any pipeline output. Pass the agreement rate back to the labeler to record in the file header.
- With arguments: the first argument is a plan in `docs/plans/`, the second a step or range, the rest are approvals for this run.

Approvals for a run are: the run's approvals (queue entry or arguments), Arthur's answers in `docs/DECISIONS.md`, and decisions the `decider` makes as Arthur's proxy. Nothing else.

Budget: live model spend within the per-run and total limits on the last `Budget reset` line in `docs/BUILD_QUEUE.md` (failed-send estimates count), read from the `llm_calls` log. After every live run, update the spend line under that reset. Only Arthur raises it.

For each step, in order:

1. Gate check. If the step needs a dependency, a network call, a live model call or an answer that is not approved, call the `decider` (step 5) before building.
2. Build. Call the `builder` with a brief: the plan file, the step id, the approvals that apply to this step (including decider BRIEF text), and the findings to fix if this is a retry.
3. Review. Call the `reviewer` with the plan file and step id. Do not pass it the builder's report.
4. Act on the verdict.
   - PASS: append the step to `docs/BUILD_LOG.md` (step, date, files, tests, open items). Run `git --no-pager status --short`; stop at step 7 if `.env` or anything under `data/raw/` or `data/snapshot/` would be included, or anything under `evals/datasets/` outside a label entry. Otherwise `git add` only the builder's FILES plus `docs/BUILD_LOG.md` and any file under `docs/` you changed in this run, and `git commit -m "<one-line message>"`: one line, imperative, no body, no trailers. Next step.
   - FIX: send the findings back to the builder (step 2). At most 2 fix rounds per step; after that, call the `decider` with the remaining findings.
   - ESCALATE, or builder STATUS BLOCKED: call the `decider` (step 5).
5. Decide. Call the `decider` with: the plan file and step, the question, the reviewer findings or builder blocker verbatim, the approvals so far, and the remaining budget.
   - DECIDE: write its RECORD into `docs/DECISIONS.md` under the heading "Decided (Arthur-proxy, Opus)"; apply its PLAN_CHANGE to the plan file; then build again (step 2) with its BRIEF added. Commit these doc changes with the step.
   - ESCALATE: stop at step 7.
   - At most one decider decision per issue and 10 per run; the same issue a second time, or an 11th decision, stops at step 7.
- The decider may not overturn an explicit answer by Arthur in `docs/DECISIONS.md` (rows with status Decided, not Arthur-proxy); it escalates instead, and you stop at step 7.
6. Never push, never commit outside step 4 or the queue commit, never make a network call, add a dependency or answer an open decision yourself; only the run's approvals and the decider can approve.
7. Stop and report to Arthur: steps finished (with test counts), commits made, every decider decision of this run (issue and answer, one line each), the question or blocker with your recommendation, and the exact reply that continues the loop.

When a run passes, report: steps built, `make lint` and `make test` results, `git --no-pager status --short`, decider decisions, live model spend, what is still open, and the commits made. Do not push.
