import * as pulumi from "@pulumi/pulumi";

// Main entry point for homelab infrastructure

// Export config for reference
export const pulumiProject = pulumi.getProject();
export const pulumiStack = pulumi.getStack();

// Import base infrastructure which sets up all core components
import { setupBaseInfra } from "@mrsimpson/homelab-base-infra";

import { homelabConfig } from "@mrsimpson/homelab-config";
// Import storage infrastructure
import {
  logBackupStatus,
  longhorn,
  persistentStorageClass,
  uncriticalStorageClass,
} from "@mrsimpson/homelab-core-infrastructure";

// Initialize base infrastructure and get the context
const baseInfra = setupBaseInfra();
export const homelab = baseInfra.context;

// Deploy storage infrastructure
// CRITICAL: Export Longhorn Helm release directly so Pulumi tracks it
// Without this, Longhorn may not be deployed even though storage classes depend on it
export const longhornStorage = longhorn;

// Export storage classes - they depend on longhorn Helm release
// This establishes the dependency chain: these classes depend on longhorn
export const storageClasses = {
  persistent: persistentStorageClass, // For critical data with R2 backups
  uncritical: uncriticalStorageClass, // For non-critical data without backups
};

// Verify storage classes were created (helps ensure longhorn is deployed)
pulumi
  .all([persistentStorageClass.metadata.name, uncriticalStorageClass.metadata.name])
  .apply(([persistentName, uncriticalName]) => {
    pulumi.log.info(
      `Storage classes exported: persistent=${persistentName}, uncritical=${uncriticalName}`
    );
  });

// Log backup configuration status
logBackupStatus();

// Export core infrastructure outputs for convenience
export const tunnelId = baseInfra.cloudflare.tunnelId;
export const tunnelCname = baseInfra.cloudflare.tunnelCname;
export const cloudflareZoneId = homelabConfig.cloudflare.zoneId;
export const domain = homelabConfig.domain;

// OAuth2-Proxy - GitHub authentication proxy
import { releases as oauth2ProxyReleases } from "@mrsimpson/homelab-core-infrastructure";

export const oauth2ProxyInstances = oauth2ProxyReleases;

// CI access for digitaleraluhut/homelab-apps: least-privilege ServiceAccount + kubeconfig.
// Apps create their own namespaces, fenced by admission policies (see ci-access).
import { createCiAccess } from "@mrsimpson/homelab-core-infrastructure";

const ciAccess = createCiAccess({
  apiServer: new pulumi.Config("homelab").get("ciApiServer") ?? "https://100.70.179.36:6443",
});
export const ciAppsKubeconfig = ciAccess.kubeconfig;

// Read-only cluster access for the AI operator account on the node (diagnostics:
// pods, logs, events, CRD status; no Secrets, no writes). Used locally on the node,
// so the API server is reached via loopback (127.0.0.1 is in the API cert SANs).
import { createOperatorAccess } from "@mrsimpson/homelab-core-infrastructure";

// "walle": the apprentice agent on the node (host role walle), same read-only rights.
const operatorAccess = createOperatorAccess({
  apiServer: "https://127.0.0.1:6443",
  readers: ["walle"],
});
export const operatorKubeconfig = operatorAccess.kubeconfig;
export const walleKubeconfig = operatorAccess.readers.walle;

// Observability stack — VictoriaMetrics + Grafana
import { setupObservability } from "@mrsimpson/homelab-observability";

const observability = setupObservability({ homelab });

export const grafanaUrl = observability.grafanaUrl;

// Applications - Import and create applications here
import { createHelloWorld } from "@mrsimpson/homelab-app-hello-world";
import { AuthType } from "@mrsimpson/homelab-core-components";

const helloWorldApp = createHelloWorld(homelab);
export const helloWorldUrl = helloWorldApp.url;

// Demo / smoke-test app: Storage validator — simple nginx-based storage test with automatic R2 backups
const rootDomain = homelabConfig.domain;

export const storageValidatorApp = homelab.createExposedWebApp("storage-validator", {
  image: "nginxinc/nginx-unprivileged:alpine",
  domain: `storage-validator.${rootDomain}`,
  port: 8080,
  storage: {
    size: "1Gi",
    storageClass: "longhorn-persistent", // Automatically enables R2 backups
    mountPath: "/usr/share/nginx/html/storage",
  },
  tags: ["storage", "validation", "persistent", "longhorn", "backup"],
});
export const storageValidatorUrl = pulumi.interpolate`https://storage-validator.${rootDomain}`;

// Demo / smoke-test app: Auth Demo — simple nginx app to test forward authentication
export const authDemoApp = homelab.createExposedWebApp("auth-demo", {
  image: "nginxinc/nginx-unprivileged:alpine",
  domain: `auth-demo.${rootDomain}`,
  port: 8080,
  auth: AuthType.FORWARD, // 🔒 Protected by Authelia forward auth
  tags: ["auth", "demo", "security", "authelia"],
});
export const authDemoUrl = pulumi.interpolate`https://auth-demo.${rootDomain}`;

// Demo / smoke-test app: OAuth2 Demo — simple nginx app to test OAuth2-Proxy GitHub authentication
export const oauth2DemoApp = homelab.createExposedWebApp("oauth2-demo", {
  image: "nginxinc/nginx-unprivileged:alpine",
  domain: `oauth2-demo.${rootDomain}`,
  port: 8080,
  auth: AuthType.OAUTH2_PROXY, // 🔒 Protected by OAuth2-Proxy (GitHub)
  oauth2Proxy: { group: "users" },
  tags: ["auth", "demo", "security", "oauth2-proxy", "github"],
});
export const oauth2DemoUrl = pulumi.interpolate`https://oauth2-demo.${rootDomain}`;

// Longhorn UI - Management interface for storage system
// Note: Using portforwarding instead of Ingress to avoid webhook validation race conditions
// To access Longhorn UI:
//   kubectl port-forward -n longhorn-system svc/longhorn-frontend 8080:80
// Then visit: http://localhost:8080

export const longhornUIUrl = "http://localhost:8080 (via port-forward)";
export const longhornUIPortForwardCommand =
  "kubectl port-forward -n longhorn-system svc/longhorn-frontend 8080:80";
export const longhornUI = {
  accessMethod: "portforward",
  command: "kubectl port-forward -n longhorn-system svc/longhorn-frontend 8080:80",
};

// Self-hosted Renovate (issue #100): a CronJob every 30 minutes with its own GitHub App.
// The App credentials come from Pulumi ESC (docs/howto/setup-renovate.md).
import { createRenovate, externalSecretsOperator } from "@mrsimpson/homelab-core-infrastructure";

// The CronJob starts Renovate every 30 minutes for all repositories. What a run may do is decided per
// repository by its renovate.json: our own app images (homelab-apps#114) and security updates at any time;
// everything else only inside the shared preset's window (Saturday mornings), so between those windows a
// run finds nothing to do for it (owner, 2026-11-24).
export const renovate = createRenovate({ externalSecretsOperator, schedule: "*/30 * * * *" });

// Self-hosted GitHub Actions runners (homelab#83, first step without MicroVMs): ARC with one scale set
// for the organization, `runs-on: homelab`. App credentials from Pulumi ESC (arcGithubApp*).
import { createGithubRunners } from "@mrsimpson/homelab-core-infrastructure";
export const githubRunners = createGithubRunners({ externalSecretsOperator });
