import * as pulumi from "@pulumi/pulumi";
import { beforeAll, describe, expect, it } from "vitest";

type Created = { type: string; name: string; inputs: Record<string, any> };
const created: Created[] = [];

beforeAll(async () => {
  pulumi.runtime.setMocks(
    {
      newResource: (args) => {
        created.push({ type: args.type, name: args.name, inputs: args.inputs });
        return { id: `${args.name}-id`, state: args.inputs };
      },
      call: (args) => args.inputs,
    },
    "homelab",
    "test",
    false
  );
  const { createGithubRunners } = await import("./index");
  const eso = new pulumi.CustomResource("test:index:Operator", "eso", {});
  createGithubRunners({ externalSecretsOperator: eso });
  await new Promise((r) => setTimeout(r, 50));
});

const named = (name: string) => created.find((c) => c.name === name)!.inputs;
const restricted = {
  allowPrivilegeEscalation: false,
  capabilities: { drop: ["ALL"] },
  runAsNonRoot: true,
};

describe("github runners: namespaces and credentials", () => {
  it("creates arc-systems and ci-github with pod security restricted", () => {
    for (const ns of ["arc-systems-ns", "ci-github-ns"]) {
      expect(named(ns).metadata.labels["pod-security.kubernetes.io/enforce"]).toBe("restricted");
    }
  });

  it("maps the App credentials from ESC to the keys ARC reads (chart values.yaml, githubConfigSecret)", () => {
    const es = named("arc-github-app-digitaleraluhut");
    expect(es.metadata.namespace).toBe("ci-github");
    expect(es.spec.data.map((d: any) => `${d.secretKey}=${d.remoteRef.key}`)).toEqual([
      "github_app_id=arcGithubAppId",
      "github_app_installation_id=arcGithubAppInstallationId",
      "github_app_private_key=arcGithubAppPrivateKey",
    ]);
  });
});

describe("github runners: one scale set per organization", () => {
  it("gives each set its own name, because the chart names its objects after it", () => {
    const names = ["digitaleraluhut", "lernapps"].map(
      (o) => named(`arc-runner-set-${o}`).values.runnerScaleSetName
    );
    expect(new Set(names).size).toBe(2);
  });
  it("registers lernapps with its own installation id and the same runs-on label", () => {
    const l = named("arc-runner-set-lernapps");
    expect(l.name).toBe("arc-lernapps");
    expect(l.values.githubConfigUrl).toBe("https://github.com/lernapps");
    expect(l.values.runnerScaleSetName).toBe("homelab-lernapps");
    expect(l.values.scaleSetLabels).toEqual(["homelab"]);
    expect(l.values.githubConfigSecret).toBe("arc-github-app-lernapps");
    const keys = named("arc-github-app-lernapps").spec.data.map((d: any) => d.remoteRef.key);
    expect(keys).toEqual([
      "arcGithubAppId",
      "arcGithubAppInstallationIdLernapps",
      "arcGithubAppPrivateKey",
    ]);
  });
});

describe("github runners: App key", () => {
  it("rebuilds the private key into a PEM ARC can parse (ExternalSecret template, engine v2)", async () => {
    const { PRIVATE_KEY_TEMPLATE } = await import("./index");
    for (const org of ["digitaleraluhut", "lernapps"]) {
      const t = named(`arc-github-app-${org}`).spec.target.template;
      expect(t.engineVersion).toBe("v2");
      expect(t.data.github_app_private_key).toBe(PRIVATE_KEY_TEMPLATE);
      expect(t.data.github_app_id).toBe("{{ .github_app_id }}");
      expect(t.data.github_app_installation_id).toBe("{{ .github_app_installation_id }}");
    }
    // header, body wrapped at 64 characters, footer
    expect(PRIVATE_KEY_TEMPLATE).toContain('regexFind "-----BEGIN [A-Z ]+-----"');
    expect(PRIVATE_KEY_TEMPLATE).toContain('regexReplaceAll "(.{64})" $b "${1}\\n"');
  });
});

describe("github runners: controller", () => {
  const c = () => named("arc-controller");
  it("installs chart 0.15.1 with the controller image pinned by digest", () => {
    expect(c().version).toBe("0.15.1");
    expect(c().values.image.tag).toMatch(/^0\.15\.1@sha256:[0-9a-f]{64}$/);
  });
  it("watches only ci-github and runs restricted as the image's user 65532", () => {
    expect(c().values.flags.watchSingleNamespace).toBe("ci-github");
    expect(c().values.podSecurityContext).toMatchObject({
      runAsUser: 65532,
      seccompProfile: { type: "RuntimeDefault" },
    });
    expect(c().values.securityContext).toMatchObject(restricted);
  });
});

describe("github runners: scale set", () => {
  const s = () => named("arc-runner-set-digitaleraluhut").values;
  const runner = () => s().template.spec.containers.find((x: any) => x.name === "runner");
  it("registers with the organization as runs-on: homelab, at most two runners", () => {
    expect(s().githubConfigUrl).toBe("https://github.com/digitaleraluhut");
    expect(s().runnerScaleSetName).toBe("homelab-digitaleraluhut");
    expect(s().scaleSetLabels).toEqual(["homelab"]);
    expect(s().githubConfigSecret).toBe("arc-github-app-digitaleraluhut");
    expect(s()).toMatchObject({ minRunners: 0, maxRunners: 2 });
  });
  it("points at the controller's service account by name", () => {
    expect(s().controllerServiceAccount).toEqual({
      namespace: "arc-systems",
      name: named("arc-controller").values.serviceAccount.name,
    });
  });
  it("uses container hooks without a work volume and no Docker daemon", () => {
    expect(s().containerMode).toEqual({ type: "kubernetes-novolume" });
    expect(JSON.stringify(s())).not.toMatch(/dind|docker\.sock|privileged/);
  });
  it("runs the pinned runner image as uid 1001 under restricted, steps without a job container allowed", () => {
    expect(runner().image).toMatch(
      /^ghcr\.io\/actions\/actions-runner:2\.339\.1@sha256:[0-9a-f]{64}$/
    );
    expect(s().template.spec.securityContext).toMatchObject({
      runAsUser: 1001,
      runAsNonRoot: true,
    });
    expect(runner().securityContext).toMatchObject(restricted);
    const env = Object.fromEntries(runner().env.map((e: any) => [e.name, e.value]));
    expect(env.ACTIONS_RUNNER_REQUIRE_JOB_CONTAINER).toBe("false");
    expect(env.ACTIONS_RUNNER_CONTAINER_HOOK_TEMPLATE).toBe("/hook/job.yaml");
  });
  it("gives the listener and job pods restricted security contexts", () => {
    expect(s().listenerTemplate.spec.containers[0]).toMatchObject({
      name: "listener",
      securityContext: restricted,
    });
    const tpl = named("arc-hook-template").data["job.yaml"];
    expect(tpl).toContain("name: $job");
    expect(tpl).toContain("allowPrivilegeEscalation: false");
    expect(tpl).toContain("type: RuntimeDefault");
  });
});
