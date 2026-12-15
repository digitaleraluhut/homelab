---
name: train-walle
description: "Train and delegate to WALL-E, the local-model apprentice: review its requests, give or replay tasks, change its environment, assess weekly, escalate if incapable."
---

# Training WALL-E

WALL-E is the homelab's apprentice (wiki page `walle`; repo `digitaleraluhut/walle`, where the operator
merges). The operator is its trainer and is responsible for everything that leaves its sandbox.
The goal is to **delegate more and more** of the operator's recurring work to it, so the operator's
time goes to what a small local model cannot do.

## Principles (owner, 2026-11-12)

1. **Immutable employee.** WALL-E has no memory between runs and must not get one. Never "tell it for
   next time". A lesson becomes a change to its data: `instructions/AGENTS.md`, `skills/`,
   `toolbox/`, `training/known.json`, or the checks in `src/`. Then **replay the same task** and keep
   the change only if the replay is right.
2. **Interpret as little as possible.** Teach it to write deterministic, read-only scripts for
   recurring questions (request kind `script`). Review scripts like code; accepted ones go into
   `toolbox/`. Its runs should become "run the script, act on the exit code".
3. **Experiment with its configuration:** instructions variants, skills, toolbox, thinking level, turn
   limit (`config.json`, per task as overrides). One lever per experiment, recorded in `progress.md`.
4. **No monkey-patching.** Never fix its work, and never dictate the fix in a review answer (no
   corrected values, names or code). Answers say what is wrong and the evidence. Work that is not good
   is rejected and discarded: abort a running task with a new token in `/srv/walle/inbox/abort`, change
   the environment (instructions, skills, tools, data, configuration), and give the task again from
   scratch on a new branch. Ask: does the environment make WALL-E capable?

## Where things are

| What | Where |
|---|---|
| Plan, stages, promotion criteria | `walle/training/PLAN.md` |
| Progress, one entry per review, experiments | `walle/training/progress.md` |
| Review procedure | `walle/review/REVIEW.md` |
| Current stage (enforced by `request_review`) | `walle/training/stage.json` |
| Its requests / the answers | `/srv/walle/outbox/{pending,reviewing,done}/`, `/srv/walle/inbox/<id>.json` |
| Stop a running task | a new token in `/srv/walle/inbox/abort` |
| Its web access (GET, allowlist) | `walle-fetch.service`, URLs in `journalctl -u walle-fetch` |
| Tasks, run inputs for replays | `/srv/walle/inbox/tasks/<id>.json`, `/srv/walle/outbox/inputs/` |
| Transcript | `journalctl -u walle` |


## Review a request

1. Follow `walle/review/REVIEW.md`. Verify every claim yourself (read-only kubectl, the wiki). Never
   run its scripts or branch code as yourself; read them. For an app, check every container (Jobs,
   init containers included) against the upstream source, all at once: subcommand, each flag, where
   configuration is read from, environment names, `securityContext` (pod security `restricted`),
   Deployment strategy (ReadWriteOnce volume → Recreate); tests must check looked-up facts.
2. Answer in `/srv/walle/inbox/<id>.json` with the verdict, what is wrong and the evidence, but not the
   fix (principle 4); move the request to `outbox/done/`. Issues and PRs you open from its work carry "Prepared by WALL-E".
3. Add the entry to `training/progress.md` (verdict, factual errors, revisions, process, craft,
   lesson) and update the summary counters. When the cause was on your side (task, environment,
   review), add a row to its "Trainer lessons" table.
4. Turn each general lesson into data (principle 1), commit with Intent/Key changes, push,
   `bin/deploy`, restart `walle.service` when it is idle.
5. For a script accepted: copy it into `walle/toolbox/`, commit, deploy.

## Give a task or replay one

```bash
cat > /tmp/t.json <<'EOF'
{"id": "<date>-t<n>", "prompt": "<task, or the content of outbox/inputs/<run>.md>", "thinkingLevel": "low"}
EOF
~/projects/digitaleraluhut/walle/bin/give-task /tmp/t.json   # runs it within 30 s; otherwise the daily cycle (05:00) picks it up
```

WALL-E runs once a day at 05:00 (owner, 2026-12-15). Anything else runs only when you ask:
`bin/give-task` (also after a review answer, without an argument). A restart starts no cycle.

A task should name the files to read (skill, wiki page) and the expected result, so the outcome can
be judged without interpretation. Every requirement must be buildable with the repo's packages and
components and every required fact reachable with WALL-E's tools; check that before giving it. To
start an attempt from scratch, list the earlier branches in `"discard": ["<repo>:<branch>"]`: the
harness removes them before the run (a sentence in the prompt is not enough).

## Watch quietly

Watch WALL-E's runs with Monitor, but do not report each event to the owner. Write how it performed
into `training/progress.md`; message the owner only for decisions, blockers or a finished review.

## Delegate more and more

- Whenever you catch yourself doing a **recurring, read-only check or routine** (verifying backups or a
  deploy, scanning for failed jobs, checking a wiki page against the cluster, collecting facts for an
  issue), ask: could WALL-E do this with a script and a short task? If yes, give it the task instead
  of doing it, and review the result.
- Prefer delegating the **checking**, keep the **deciding**: WALL-E prepares, you decide and publish.
- Keep a list "Delegated" in `progress.md`: what it does now that you did before, since when.
- Widen its stage (`PLAN.md`) when the promotion criteria are met: propose it to the owner with the
  evidence from `progress.md`; the owner confirms, then change `stage.json`.

## Weekly (or after 5 requests)

Update the summary in `progress.md`: counters, factual-error streak, scripts in the toolbox, what was
delegated, experiments and their results. Check the promotion criteria and the escalation criteria.

## Escalate when WALL-E is not capable enough

If training does not work, say so instead of carrying it along. Escalate when **any** of these holds:

- A task still fails after **3 replays**, each with an improved instruction, skill or script, and
  experiments with the thinking level did not help.
- Over the last 10 requests, **more than half** contained factual errors, with no downward trend.
- No promotion after **4 weeks or 20 requests** in a stage, with the criteria not getting closer.
- Reviewing and correcting it costs clearly more of your time than doing the work yourself, for a
  month, without improvement.

Then open an issue in `homelab` and assign it to the owner:

```bash
gh issue create -R digitaleraluhut/homelab --assignee mrsimpson \
  --title "WALL-E: training is not working (<short reason>)" --body "<evidence and options>"
```

The body holds: which criterion holds, the evidence (counters and the relevant `progress.md` entries,
links to the walle repo), what you changed and replayed, and options for the owner, for example a
larger local model (e.g. the qwen3.8-27b lane), a different harness or configuration, narrowing its
job to scripted checks only, or retiring it. No secret values, IPs or account IDs (the issue is public).
Record the escalation in `progress.md`.
