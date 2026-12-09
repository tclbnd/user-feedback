import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean strips hostNetwork and privileged flag", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t1-"));
  try {
    const fp = path.join(dir, "w.json");
    const dig = "b".repeat(64);
    fs.writeFileSync(fp, JSON.stringify({
      workloads: [{
        name: "web",
        namespace: "default",
        hostNetwork: true,
        automountServiceAccountToken: false,
        containers: [{
          name: "c1",
          image: `ghcr.io/org/web@sha256:${dig}`,
          securityContext: { privileged: true, allowPrivilegeEscalation: false, runAsNonRoot: true, runAsUser: 10001, readOnlyRootFilesystem: true, capabilities: { add: [], drop: ["ALL"] } },
        }],
      }],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["k8sguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.workloads_kept, 1);
    assert.equal(out.config.workloads[0].hostNetwork, false);
    assert.equal(out.config.workloads[0].containers[0].securityContext.privileged, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean plugin dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/core.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/permissions.json"), JSON.stringify({ allowedPermissions: ["pods:read"] }));
    fs.writeFileSync(path.join(dir, "console-manifest.json"), JSON.stringify({
      entry: "core",
      schemaFile: "schemas/permissions.json",
      modules: { core: { file: "plugins/core.mjs", kind: "core", integrity: sri, imports: [], permissions: ["pods:read"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["k8sguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
