import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "dompurix.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe form markup", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-b1-"));
  const p = path.join(dir, "doc.html");
  fs.writeFileSync(p, '<form action="/submit" method="post"><label for="email-box">Email</label><input id="email-box" name="user_email" type="email"></form>');
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.ok(d.html.includes('action="/submit"'));
  assert.ok(d.html.includes('id="email-box"'));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic viteaudit passes clean manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "console.log(1);\n";
  fs.writeFileSync(path.join(dir, "assets/main.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "manifest.json"),
    JSON.stringify({ "src/main.ts": { file: "assets/main.js", isEntry: true, imports: [], integrity: sri } })
  );
  const d = runCli(["viteaudit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});
