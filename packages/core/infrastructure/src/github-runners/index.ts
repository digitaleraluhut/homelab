import * as k8s from "@pulumi/kubernetes";
import type * as pulumi from "@pulumi/pulumi";

/**
 * Self-hosted GitHub Actions runners (homelab#83, first step without MicroVMs): actions-runner-controller
 * (ARC, runner scale sets) with one scale set for the organization.
 *
 * - The controller and the scale set's listener run in namespace arc-systems, the runners in ci-github;
 *   both namespaces pod security restricted. The controller watches only ci-github.
 * - One scale set per organization (a scale set registers with one organization). Registration through
 *   the owner's GitHub App, installed on each organization; its credentials come from Pulumi ESC
 *   (arcGithubAppId, arcGithubAppPrivateKey, one installation id per organization) through one
 *   ExternalSecret per organization with the keys ARC reads (github_app_id,
 *   github_app_installation_id, github_app_private_key; chart values.yaml, githubConfigSecret).
 * - Workflows use `runs-on: homelab`. Each job gets a fresh runner pod (ephemeral, uid 1001), without a
 *   Docker daemon. Steps run in the runner container; a job with `container:` gets its own pod through
 *   the container hooks (containerMode kubernetes-novolume, no volume), with the hook template below.
 * - Which repositories may use it is set in the organization's runner group (default group: private
 *   repositories only, unless "Allow public repositories" is switched on).
 * - Isolation: containers on the node; untrusted code needs MicroVMs (homelab#83, ADR 019).
 */

const CONTROLLER_NAMESPACE = "arc-systems";
const RUNNER_NAMESPACE = "ci-github";
const LABELS = {
  "app.kubernetes.io/managed-by": "pulumi-homelab",
  "app.kubernetes.io/part-of": "github-runners",
};
const CHARTS = "oci://ghcr.io/actions/actions-runner-controller-charts";
// Chart and controller release gha-runner-scale-set-0.15.1 (2026-10-23).
// Source: https://github.com/actions/actions-runner-controller/releases/tag/gha-runner-scale-set-0.15.1
export const CHART_VERSION = "0.15.1";
// Controller image of that release; distroless, USER 65532 (Dockerfile at the tag).
export const CONTROLLER_IMAGE = {
  repository: "ghcr.io/actions/gha-runner-scale-set-controller",
  tag: "0.15.1@sha256:4b51a20db717b194e2f3fa96cfe2ddcb21602811f79053c75fd1a383517b9f90",
};
// Runner v2.339.1 (2026-12-16), user runner uid 1001, group docker gid 123 (images/Dockerfile at v2.339.1).
// renovate: image
export const RUNNER_IMAGE =
  "ghcr.io/actions/actions-runner:2.339.1@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f";
const RUNNER_UID = 1001;
const RUNNER_GID = 123;

const restrictedPod = (uid: number, gid: number) => ({
  runAsNonRoot: true,
  runAsUser: uid,
  runAsGroup: gid,
  fsGroup: gid,
  seccompProfile: { type: "RuntimeDefault" },
});
const restrictedContainer = {
  allowPrivilegeEscalation: false,
  capabilities: { drop: ["ALL"] },
  runAsNonRoot: true,
  seccompProfile: { type: "RuntimeDefault" },
};

// Pod template for job containers (`container:` in a workflow), read by the container hook
// (ACTIONS_RUNNER_CONTAINER_HOOK_TEMPLATE; actions/runner-container-hooks, packages/k8s/README.md:
// the container named $job is merged into the job pod).
export const HOOK_TEMPLATE = `spec:
  securityContext:
    runAsNonRoot: true
    runAsUser: ${RUNNER_UID}
    runAsGroup: ${RUNNER_GID}
    fsGroup: ${RUNNER_GID}
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: $job
      securityContext:
        allowPrivilegeEscalation: false
        capabilities:
          drop: [ALL]
        runAsNonRoot: true
      resources:
        limits:
          cpu: "2"
          memory: 4Gi
`;

// The App key as ESC hands it over can lose its line breaks (one line with spaces, or literal "\n";
// see renovate/mint-token.mjs normalizePem); ARC needs a PEM it can parse. The ExternalSecret template
// (engine v2, sprig) rebuilds header, body wrapped at 64 characters, footer; a well-formed key stays
// the same key.
export const PRIVATE_KEY_TEMPLATE = [
  '{{- $k := .github_app_private_key | replace "\\\\n" "\\n" | trim -}}',
  '{{- $h := regexFind "-----BEGIN [A-Z ]+-----" $k -}}',
  '{{- $f := regexFind "-----END [A-Z ]+-----" $k -}}',
  '{{- $b := regexReplaceAll "\\\\s+" ($k | replace $h "" | replace $f "") "" -}}',
  "{{ $h }}",
  '{{ regexReplaceAll "(.{64})" $b "${1}\\n" | trimSuffix "\\n" }}',
  "{{ $f }}",
  "",
].join("\n");

export interface RunnerOrg {
  /** GitHub organization the scale set registers with. */
  org: string;
  /** ESC key holding the App's installation id on this organization. */
  installationIdKey: string;
}

export const DEFAULT_ORGS: RunnerOrg[] = [
  { org: "digitaleraluhut", installationIdKey: "arcGithubAppInstallationId" },
  { org: "lernapps", installationIdKey: "arcGithubAppInstallationIdLernapps" },
];

export interface GithubRunnersArgs {
  externalSecretsOperator: pulumi.Resource;
  storeName?: string;
  orgs?: RunnerOrg[];
  /** The `runs-on` label, the same in every organization (scaleSetLabels; the set itself is <label>-<org>). */
  scaleSetName?: string;
  /** Runner group in the organizations' settings. */
  runnerGroup?: string;
  /** Per organization. */
  maxRunners?: number;
}

export function createGithubRunners(args: GithubRunnersArgs, opts?: pulumi.ResourceOptions) {
  const storeName = args.storeName ?? "pulumi-esc";
  const scaleSetName = args.scaleSetName ?? "homelab";

  const namespaces = [CONTROLLER_NAMESPACE, RUNNER_NAMESPACE].map(
    (name) =>
      new k8s.core.v1.Namespace(
        `${name}-ns`,
        {
          metadata: {
            name,
            labels: {
              ...LABELS,
              "pod-security.kubernetes.io/enforce": "restricted",
              "pod-security.kubernetes.io/audit": "restricted",
              "pod-security.kubernetes.io/warn": "restricted",
            },
          },
        },
        opts
      )
  );

  const hookTemplate = new k8s.core.v1.ConfigMap(
    "arc-hook-template",
    {
      metadata: { name: "hook-template", namespace: RUNNER_NAMESPACE, labels: LABELS },
      data: { "job.yaml": HOOK_TEMPLATE },
    },
    { ...opts, dependsOn: namespaces }
  );

  const controller = new k8s.helm.v3.Release(
    "arc-controller",
    {
      name: "arc",
      chart: `${CHARTS}/gha-runner-scale-set-controller`,
      version: CHART_VERSION,
      namespace: CONTROLLER_NAMESPACE,
      values: {
        image: CONTROLLER_IMAGE,
        podSecurityContext: restrictedPod(65532, 65532),
        securityContext: restrictedContainer,
        resources: { requests: { cpu: "20m", memory: "64Mi" }, limits: { memory: "256Mi" } },
        serviceAccount: { create: true, name: "arc-gha-rs-controller" },
        flags: { logLevel: "info", watchSingleNamespace: RUNNER_NAMESPACE },
      },
    },
    { ...opts, dependsOn: namespaces }
  );

  const scaleSets = (args.orgs ?? DEFAULT_ORGS).map(({ org, installationIdKey }) => {
    const secretName = `arc-github-app-${org}`;
    const secret = new k8s.apiextensions.CustomResource(
      `arc-github-app-${org}`,
      {
        apiVersion: "external-secrets.io/v1beta1",
        kind: "ExternalSecret",
        metadata: { name: secretName, namespace: RUNNER_NAMESPACE, labels: LABELS },
        spec: {
          refreshInterval: "1h",
          secretStoreRef: { name: storeName, kind: "ClusterSecretStore" },
          target: {
            name: secretName,
            creationPolicy: "Owner",
            template: {
              engineVersion: "v2",
              data: {
                github_app_id: "{{ .github_app_id }}",
                github_app_installation_id: "{{ .github_app_installation_id }}",
                github_app_private_key: PRIVATE_KEY_TEMPLATE,
              },
            },
          },
          data: [
            { secretKey: "github_app_id", remoteRef: { key: "arcGithubAppId" } },
            {
              secretKey: "github_app_installation_id",
              remoteRef: { key: installationIdKey },
            },
            { secretKey: "github_app_private_key", remoteRef: { key: "arcGithubAppPrivateKey" } },
          ],
        },
      },
      { ...opts, dependsOn: [...namespaces, args.externalSecretsOperator] }
    );

    const scaleSet = new k8s.helm.v3.Release(
      `arc-runner-set-${org}`,
      {
        name: `arc-${org}`,
        chart: `${CHARTS}/gha-runner-scale-set`,
        version: CHART_VERSION,
        namespace: RUNNER_NAMESPACE,
        values: {
          githubConfigUrl: `https://github.com/${org}`,
          githubConfigSecret: secretName,
          // The chart names its objects after runnerScaleSetName (homelab-gha-rs-…), so each organization's
          // set needs its own name in the shared namespace; runs-on uses the extra label.
          runnerScaleSetName: `${scaleSetName}-${org}`,
          scaleSetLabels: [scaleSetName],
          runnerGroup: args.runnerGroup ?? "default",
          minRunners: 0,
          maxRunners: args.maxRunners ?? 2,
          controllerServiceAccount: {
            namespace: CONTROLLER_NAMESPACE,
            name: "arc-gha-rs-controller",
          },
          containerMode: { type: "kubernetes-novolume" },
          listenerTemplate: {
            spec: {
              securityContext: restrictedPod(65532, 65532),
              containers: [{ name: "listener", securityContext: restrictedContainer }],
            },
          },
          template: {
            spec: {
              securityContext: restrictedPod(RUNNER_UID, RUNNER_GID),
              containers: [
                {
                  name: "runner",
                  image: RUNNER_IMAGE,
                  command: ["/home/runner/run.sh"],
                  env: [
                    // Steps of a job without `container:` run in the runner container itself.
                    { name: "ACTIONS_RUNNER_REQUIRE_JOB_CONTAINER", value: "false" },
                    { name: "ACTIONS_RUNNER_CONTAINER_HOOK_TEMPLATE", value: "/hook/job.yaml" },
                  ],
                  securityContext: restrictedContainer,
                  resources: {
                    requests: { cpu: "100m", memory: "256Mi" },
                    limits: { cpu: "2", memory: "4Gi" },
                  },
                  volumeMounts: [{ name: "hook-template", mountPath: "/hook", readOnly: true }],
                },
              ],
              volumes: [{ name: "hook-template", configMap: { name: "hook-template" } }],
            },
          },
        },
      },
      { ...opts, dependsOn: [controller, secret, hookTemplate] }
    );
    return { org, secret, scaleSet };
  });

  return { controller, scaleSets };
}
