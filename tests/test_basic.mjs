import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "emlshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe email markup", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "eml-b1-"));
  const p = path.join(dir, "m.html");
  fs.writeFileSync(p, '<div><p style="color: #222">Hello <b>Team</b></p><a href="https://ok.test/doc">Read</a><img src="cid:logo-1" alt="Logo" width="120" height="40"></div>');
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.ok(d.html.includes("<b>Team</b>"));
  assert.ok(d.html.includes('href="https://ok.test/doc"'));
  assert.ok(d.html.includes('src="cid:logo-1"'));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic audit passes clean email manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "eml-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "export const r = 1;\n";
  fs.writeFileSync(path.join(dir, "assets/renderer.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "email-manifest.json"),
    JSON.stringify({
      rendererEntry: { file: "assets/renderer.js", integrity: sri },
      templates: {},
      chunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});
