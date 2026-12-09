import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("cspbox.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe microapp sandbox config", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-t1-"));
  try {
    const fp = path.join(tmp, "s.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        hostOrigin: "https://host.public.test",
        iframes: [
          {
            id: "chart",
            src: "/widgets/chart",
            srcdoc: "<p>Safe chart</p>",
            sandbox: ["allow-scripts", "allow-forms"],
            allow: ["clipboard-read 'self'"],
          },
        ],
        messageRoutes: [
          {
            id: "r1",
            targetOrigin: "https://partner.public.test",
            allowedOrigins: ["https://partner.public.test"],
            allowWildcard: false,
          },
        ],
        permissionsPolicy: { camera: ["'none'"] },
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_escape, 0);
    assert.equal(res.blocked_origin, 0);
    assert.equal(res.blocked_xss, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid microapp dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sh = Buffer.from("export const shell=1;\n");
    const app = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "shell.js"), sh);
    fs.writeFileSync(path.join(assets, "app.js"), app);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "microapp-manifest.json"),
      JSON.stringify({
        shellEntry: { file: "assets/shell.js", integrity: sri(sh) },
        mountPoints: ["#main"],
        apps: { a1: { entry: "assets/app.js", styles: [], containerSelector: "#main", sharedDeps: [], integrity: sri(app) } },
        shared: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
    assert.deepEqual(res.import_cycles, []);
    assert.deepEqual(res.secret_findings, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
