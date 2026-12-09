import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("swshield.mjs");

function runCli(args) {
  const out = execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" });
  return JSON.parse(out);
}

test("clean basic safe manifest and routes", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sw-t1-"));
  try {
    const fp = path.join(tmp, "pwa.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        manifest: {
          name: "Demo App",
          short_name: "Demo",
          description: "Offline reader",
          scope: "/app/",
          start_url: "/app/index.html",
          shortcuts: [{ name: "Home", url: "/app/home" }],
          icons: [{ src: "/assets/icon.png" }],
        },
        routes: [
          {
            id: "static",
            pattern: "/app/static/",
            strategy: "CacheFirst",
            cacheName: "static-v1",
            varyHeaders: ["Accept"],
            allowOpaque: false,
            maxAgeSeconds: 3600,
          },
        ],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_redirect, 0);
    assert.equal(res.blocked_cache, 0);
    assert.equal(res.blocked_xss, 0);
    assert.equal(res.config.manifest.start_url, "/app/index.html");
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit basic valid precache bundle", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sw-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sw = Buffer.from("self.skipWaiting();\n");
    const app = Buffer.from("export const app = 1;\n");
    fs.writeFileSync(path.join(assets, "sw.js"), sw);
    fs.writeFileSync(path.join(assets, "app.js"), app);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const rev = (b) => "sha256:" + crypto.createHash("sha256").update(b).digest("hex");
    fs.writeFileSync(
      path.join(tmp, "precache-manifest.json"),
      JSON.stringify({
        swEntry: { file: "assets/sw.js", integrity: sri(sw) },
        precache: {
          app: { file: "assets/app.js", revision: rev(app), isCritical: true, imports: [], integrity: sri(app) },
        },
        runtimeChunks: {},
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
