# Self-hosted GitHub Actions runners

Code: `packages/core/infrastructure/src/github-runners` (ARC runner scale sets, homelab#83 first step).

1. GitHub App in the organization with "Self-hosted runners: read & write" (organization permissions),
   installed on the organization.
2. Credentials into Pulumi ESC:
   ```bash
   E=mrsimpson/homelab/dev
   pulumi env set $E arcGithubAppId <app-id> --string
   pulumi env set $E arcGithubAppInstallationId <installation-id> --string
   pulumi env set $E arcGithubAppPrivateKey --secret --file <key>.pem
   ```
3. Deploy. The scale set appears under Organization settings → Actions → Runners as `homelab`.
4. Which repositories may use it: the runner group (`default`). The default group serves private
   repositories only; never allow public repositories while forks' pull requests could run on it.
5. Workflows: `runs-on: homelab`. Each job gets a fresh runner pod (uid 1001, pod security restricted,
   no Docker daemon, no `sudo`); `container:` jobs get their own pod through the container hooks.

Check: `kubectl -n arc-systems get pods` (controller and the listener `homelab-…-listener`), then a
workflow run; its runner pod appears in `ci-github` while the job runs.
