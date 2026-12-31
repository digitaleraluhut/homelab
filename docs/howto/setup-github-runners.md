# Self-hosted GitHub Actions runners

Code: `packages/core/infrastructure/src/github-runners` (ARC runner scale sets, homelab#83 first step).

1. GitHub App in the organization with "Self-hosted runners: read & write" (organization permissions),
   installed on the organization.
2. Install the App on every organization that uses the runners (digitaleraluhut, lernapps). Credentials into Pulumi ESC (one installation id per organization):
   ```bash
   E=mrsimpson/homelab/dev
   pulumi env set $E arcGithubAppId <app-id> --string
   pulumi env set $E arcGithubAppInstallationId <installation-id digitaleraluhut> --string
   pulumi env set $E arcGithubAppInstallationIdLernapps <installation-id lernapps> --string
   pulumi env set $E arcGithubAppPrivateKey --secret --file <key>.pem
   ```
3. Deploy. In each organization a scale set appears under Organization settings → Actions → Runners as `homelab-<organization>`, with the label `homelab`.
4. Which repositories may use it (owner, 2026-12-30: all repositories of both organizations, the owner is
   the only contributor): in each organization, runner group `default` → "Allow public repositories",
   and Settings → Actions → "Fork pull request workflows from outside collaborators" →
   "Require approval for all external contributors". Pull requests from branches of the organization
   run; pull requests from forks run only after the owner approves them.
5. Workflows: `runs-on: homelab`. Each job gets a fresh runner pod (uid 1001, pod security restricted,
   no Docker daemon, no `sudo`); `container:` jobs get their own pod through the container hooks.

Check: `kubectl -n arc-systems get pods` (controller and the listener `homelab-…-listener`), then a
workflow run; its runner pod appears in `ci-github` while the job runs.
