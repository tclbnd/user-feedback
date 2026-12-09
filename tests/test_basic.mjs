import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean drops http dependency repository", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "helm-t1-"));
  try {
    const fp = path.join(dir, "c.json");
    const dig = "sha256:" + "a".repeat(64);
    fs.writeFileSync(fp, JSON.stringify({
      name: "demo",
      version: "1.0.0",
      dependencies: [
        { name: "bad", repository: "http://evil.test/charts", version: "1.0.0", digest: dig },
        { name: "ok", repository: "https://charts.public.test/repo", version: "1.2.3", digest: dig },
      ],
      hooks: [],
      values: {},
      templates: [],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["helmguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.deps_kept, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean store dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "helm-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "assets/shell.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/channels.json"), JSON.stringify({ allowedChannels: ["stable"] }));
    fs.writeFileSync(path.join(dir, "store-manifest.json"), JSON.stringify({
      entry: "shell",
      catalogSchema: "schemas/channels.json",
      assets: { shell: { file: "assets/shell.mjs", layer: "shell", integrity: sri, deps: [], channels: ["stable"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["helmguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
