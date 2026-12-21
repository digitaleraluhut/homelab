---
name: local-subagent
description: "Run a subagent in the coder account under the nono sandbox through ACP with the acp command: pi on a local model (default) or Antigravity (agy) with the owner's Google models; for prototypes, research and routine repository work in parallel, without your credentials."
---
# Local subagents (acp)

A subagent is pi (behind the `pi-acp` adapter) on a local router model, started through ACP in the
`coder` account and sandboxed by nono: it can write only its workspace (`~coder/acp/<id>/work`), reach the network and
the router, and cannot read any credential (gh token, LiteLLM key, Claude, ssh). It works on its own
(no permission prompts). Background: wiki page `local-subagents`.

## When

- Use: prototypes, research, routine edits across repositories, a second opinion, work parallel to
  WALL-E.
- Do not use: anything with secrets, cluster changes, pushing or merging. You push, after review.
- One model at a time on the router: if WALL-E or another session uses a different model, every
  turn swaps (40-60 s). Prefer the model already loaded (`curl -s localhost:8080/models`).
- The router has one slot per model: while WALL-E runs, the subagent's requests queue behind its
  turns, and a turn can take many minutes (pi retries timed-out requests on its own).

## Agents

| `--agent` | What | Models | Cost, limits |
|---|---|---|---|
| `pi` (default) | pi via pi-acp | local router (`--model qwen4-35b-a3b`, ...) | free; one model at a time, slots shared with WALL-E |
| `agy` | Antigravity's own ACP server | the owner's Antigravity subscription (Gemini and others it lists; `--model <id>`, else its default) | the owner's quota; fast, strong |

`agy` reads the owner's Google login inside the sandbox (accepted by the owner, 2026-12-16); gh,
LiteLLM, Claude and ssh stay unreadable for both. A model id agy does not list is logged in
`events.jsonl` and its default is kept. Use `agy` for work where the local models are too weak or slow.

GitHub access for `agy`: `--profile antigravity-<name>` picks a nono profile from coder's
`~/.config/nono/profiles` that extends `nolabs-ai/antigravity` with a credential route. The agent
calls the GitHub API at `$GITHUB_BASE_URL` with the phantom token `$GH_TOKEN`; nono's proxy inserts
the account's real token and enforces the profile's endpoint rules (e.g. no merge). `git push` does
not work that way; you push. `acp resume <id> --profile P` changes it for a stopped session.

## Commands

```bash
# workspace: repositories, branches (created from base if missing), one worktree each
cat > /tmp/spec.json <<'J'
{"repos": [{"repo": "digitaleraluhut/homelab-apps", "branch": "spike/x", "base": "main"}]}
J
acp start <id> --spec /tmp/spec.json [--agent pi|agy] [--model M] [--profile P]   # prints sessionId, cwd
acp say <id> "<task or follow-up>" [--timeout 30]             # one turn; reply, tools, stop reason
acp status <id>      acp list
acp cancel <id>                                               # cancel the running turn
acp stop <id>        acp resume <id>                          # end the process; continue later (session/load)
acp diff <id>                                                 # status, new commits, diff per worktree
acp patch <id> <repo> > /tmp/p.mbox                           # its commits; git am in your own clone, then push
acp cleanup <id>                                              # stop and remove the workspace
```

`<id>`: lowercase letters, digits, dashes. Several turns form one conversation; `say` blocks until
the turn ends (end_turn, cancelled, timeout).

## Rules

1. Give each turn a concrete goal and say how to verify it (tests to run, files to change).
2. Review the result yourself before using it: `acp diff <id>` (`/home/coder` is private to you
   otherwise). Run tests by asking the subagent and checking its output, or apply the diff in your
   own worktree and run them there.
3. Never paste its output into a PR without checking it; mark what you did not verify.
4. Clean up workspaces you no longer need (`acp cleanup`).
5. In the coder account (Remote Control `flinker-coder`) the workspaces are your own files
   (`~/acp/<id>/work`), and you can commit and push from them. Do not run code the subagent wrote
   outside its sandbox (tests, scripts, hooks): you run with the account's tokens. Ask the subagent
   to run it, or read it first.
6. Logs: `~/.local/state/acp/<id>/events.jsonl` (prompts, tools, permissions, stop reasons).
