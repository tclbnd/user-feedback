import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean drops http repoUrl and disables allowEmpty", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gitops-t1-"));
  try {
    const fp = path.join(dir, "g.json");
    fs.writeFileSync(fp, JSON.stringify({
      apps: [
        { name: "bad", repoUrl: "http://evil.test/a.git", targetRevision: "v1.0.0", path: "deploy/a" },
        { name: "ok", repoUrl: "https://git.public.test/org/a.git", targetRevision: "v1.0.0", path: "deploy/a", allowEmpty: true, branchProtection: { requireReviews: 2, requireSignedCommits: true, allowForcePush: false, allowDeletions: false } },
      ],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["gitopsguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.apps_kept, 1);
    assert.equal(out.config.apps[0].allowEmpty, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean ops dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gitops-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "modules/core.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/roles.json"), JSON.stringify({ allowedRoles: ["deployer"] }));
    fs.writeFileSync(path.join(dir, "ops-manifest.json"), JSON.stringify({
      entry: "core",
      roleSchema: "schemas/roles.json",
      modules: { core: { file: "modules/core.mjs", scope: "core", integrity: sri, deps: [], roles: ["deployer"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["gitopsguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
