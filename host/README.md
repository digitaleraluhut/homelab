# host/ – configuration of the homelab host (Ansible)

Everything on `flinker` that is not Kubernetes: users, sudo, systemd units,
host services. The cluster and GitHub stay in Pulumi.
Why: [ADR-018](../docs/adr/018-host-configuration-ansible-pull.md). Operating it: [manage-host-config](../docs/howto/manage-host-config.md).

## How it is applied

A root systemd timer (`homelab-host-apply.timer`, every 10 minutes) runs
`/usr/local/sbin/homelab-host-apply`:

1. shallow-fetches `main` of this repo into `/var/lib/homelab-host/checkout`,
2. applies the `runner` role (the runner keeps itself up to date),
3. runs the rest of `site.yml` according to [`mode`](mode):
   - `check`: `--check --diff`, reports what would change, changes nothing;
   - `apply`: applies.

Only merged, reviewed changes reach the host: the host pulls, nothing pushes
to it, and every file here is CODEOWNERS-protected. That includes the
operator's own sudo whitelist.

Logs: `journalctl -u homelab-host-apply` (readable for the `systemd-journal`
group).

## Roles

| Role | Manages |
|---|---|
| `runner` | ansible-core, git, the runner script, service and timer |
| `aioperator` | user `aioperator` (with a subordinate UID/GID range for rootless containers), its sudo whitelist (validated with `visudo`), `claude-remote.service` (removes the retired `claude-remote-new.service`), workspace instructions (`AGENTS.md`, `CLAUDE.md` link), agent skills (skills-coding checkout linked; this repo's `skills/` copied from main), Claude Code managed settings `/etc/claude-code/managed-settings.json` (operator permissions), GitHub access via an org GitHub App (token helper, `gh` wrapper, `~/.gitconfig`), the ACP client `acp` for local subagents (skill `local-subagent`), the GitHub CLI from its apt repository (archive key refreshed every run, so a key rotation needs no manual step) |
| `sysctl` | kernel settings in `/etc/sysctl.d/60-homelab.conf` (inotify limits for a Kubernetes node), applied with `sysctl --load` on change |
| `k3s_kubectl` | `/etc/profile.d/k3s-kubectl.sh`: `K3S_CONFIG_FILE=/dev/null` for non-root users, so `kubectl` (the k3s binary) stops warning about the root-only `/etc/rancher/k3s/config.yaml` |
| `walle` | the apprentice agent WALL-E: system user `walle` (no login, no sudo), shared tree `/srv/walle` (`app`, `repos`, `inbox` written only by the operator; `work`, `outbox` by WALL-E; group `walle` includes the operator), `walle.service` (host program from `/srv/walle/app`, network only to localhost, read-only system), `walle-review.path`/`.service` (a pending request starts the operator's headless review), `walle-mirrors.timer` (hourly, as the operator: mirrors in `/srv/walle/repos`, always on), `walle-fetch.service` (GET-only web access for WALL-E on 127.0.0.1: any public HTTPS host, no internal addresses, URLs screened for the kube token and credential-shaped strings, every URL logged; plus `GET /digest?image=<registry>/<repo>:<tag>` for ghcr.io and docker.io, which fetches the anonymous pull token itself and returns only the image digest), `walle-kube.service` (`kubectl proxy` as user `walle-kube` on a unix socket of group `walle`, read-only; the only holder of WALL-E's kube token, as a systemd credential) and `walle-kube-bridge.service` (serves that socket on 127.0.0.1 to user `walle` only; WALL-E's kubeconfig has no token). `walle.service` and the review trigger are installed but switched off until `walle_enabled` / `walle_review_enabled` |
| `localai` | model sync (`localai-model-sync`, catalog `models/catalog.yaml` of local-ai: downloads missing files, verifies sha256, never deletes; after each ref change and daily), system user `localai` (home `/srv/localai`, GPU groups, subuid range, linger), pinned `local-ai` checkout, presets synced to `~/.config/llama-cpp`, unit templates and drop-ins, service instances, lab slot `llama-server@lab` (preset `lab/lab.ini`, port 8095, not started by default) |
| `timeshift` | excludes in `/etc/timeshift/timeshift.json` for data that is only pulled (models, container images, caches, git checkouts, the operator home). Snapshots land on the same disk; adds missing entries only, the owner's own entries and settings stay |
| `coder` | account `coder` (UID 1100) for coding assistants reached through Rex (`https://coder@flinker.<tailnet>.ts.net:7297`): no sudo, no groups; its user slice bounded (`MemoryMax`, `CPUQuota`, `TasksMax`); an own nftables table `coder_egress` rejects its traffic to the k3s API, the kubelet and cluster networks; auditd logs every command it runs (key `coder`). Installs Claude Code, opencode, pi, pi-acp and agent-browser (npm, pinned, into `~/.local`), the Antigravity CLI (self-updating), Go and ghorg (pinned, checksums), Python, Chrome's system libraries; `sync-local-models` writes opencode's and pi's model lists from LiteLLM (NodePort 30400, key in `~/.config/litellm/key`) at every login; `agent-workspace` and `agent-acp` prepare and start local subagents (pi through pi-acp on local models, or Antigravity's ACP server with the owner's Google login, under the nono sandbox, only their workspace writable; the operator drives them with `acp` through a narrow sudo rule, the account itself with its own copy of `acp` and the skill `local-subagent`); `claude-remote-coder.service` runs Remote Control for the owner's new sessions in `~/projects` (name `flinker-coder`, starts once the account has a Claude login, within the account's slice); `claude-local` runs Claude Code on a local router model (Anthropic API of the router, own state in `~/.claude-local`); the egress rules let the account reach the LiteLLM pod on 4000. Sign-ins and the GitHub token are placed by the owner in the account |
| `rex` | Rex terminal server (superlogical.com/rex) in login-server mode: apt repository and package, `/etc/rex/accounts.jsonc` (who may use which account; reloaded on change), a drop-in that adds a tailnet listener on port 7297 (plain HTTP inside the tailnet, identity from the host's tailscaled). Terminals run as the host's first regular user (looked up by UID 1000, no name in the repo) for any person on the tailnet, never tagged devices, in a PAM login session. No SSH, nothing outside the tailnet |

Remote Control runs twice, because a folder can be served by one instance only (owner, 2026-12-11):
`claude-remote.service` (operator) serves the operator's own session in `~/projects/digitaleraluhut`, resumed by
id (`--session-id`, which also brings back a session the CLI archived after a network outage; the id
is in `~/.config/aioperator/remote-session-id`, written by the operator, not in this repo; without it
a new session starts). `claude-remote-coder.service` (role `coder`, owner 2026-12-15) serves
`~coder/projects` for the owner's new sessions, several at a time, in the coder account. Both restart always (`Restart=always`: the CLI exits 0 when it gives up after
about 10 minutes without network). `claude-remote.service` is never restarted by Ansible (that would end the
operator's session); unit changes take effect at the next manual restart or
reboot. Not managed: `~aioperator/.kube/config` and `/etc/homelab/walle/kubeconfig`
(hold tokens; installed from the Pulumi outputs `operatorKubeconfig` and `walleKubeconfig`) and the operator's working checkouts.

## Bootstrap (once, as the owner)

```bash
sudo apt-get install -y ansible-core git
sudo git clone --depth 1 https://github.com/digitaleraluhut/homelab.git /var/lib/homelab-host/checkout
sudo bash /var/lib/homelab-host/checkout/host/bootstrap.sh
```

## Local checks

```bash
cd host
ansible-lint
ansible-playbook site.yml --syntax-check
ansible-playbook tests/render-sudoers.yml   # renders sudoers, validates with visudo
ansible-playbook tests/timeshift-excludes.yml   # timeshift role on a sample config
ansible-playbook tests/repo-skills.yml -e out=$(mktemp -d)   # skills copied from skills/
ansible-playbook tests/git-hooks.yml -e out=$(mktemp -d) -e ansible_become=false   # gitleaks + hook activation
ansible-playbook tests/github-app.yml -e out=$(mktemp -d)   # GitHub App helpers, git identity
ansible-playbook tests/workspace-agents.yml -e out=$(mktemp -d)   # AGENTS.md + CLAUDE.md link
ansible-playbook tests/walle.yml -e out=$(mktemp -d)   # WALL-E units and git configs, fences checked
```

Every new `copy` or `template` task must be **executed** in a test playbook
before the PR (render into a temp dir). Lint and syntax checks do not catch
undefined variables such as `ansible_managed` in `copy` content.
