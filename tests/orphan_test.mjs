import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

test("orphan detection walks nested dirs, excludes maps, sorts output", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "orph-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "publish/a/nested/deep"), { recursive: true });
  fs.writeFileSync(path.join(dir, "publish/a/entry.js"), "e\n");
  fs.writeFileSync(path.join(dir, "publish/a/registered.mjs"), "r\n");
  fs.writeFileSync(path.join(dir, "publish/a/nested/deep/z.mjs"), "z\n");
  fs.writeFileSync(path.join(dir, "publish/a/nested/a.mjs"), "a\n");
  fs.writeFileSync(path.join(dir, "publish/a/registered.mjs.map"), "{}");
  fs.writeFileSync(path.join(dir, "publish/a/notes.txt"), "notes\n");
  const release = {
    containers: [{
      name: "a",
      entry: { path: "publish/a/entry.js", integrity: "" },
      fragments: [{ id: "r", path: "publish/a/registered.mjs", requires: [] }],
    }],
  };
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify(release));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
  assert.deepEqual(report.orphan_assets, [
    "publish/a/nested/a.mjs",
    "publish/a/nested/deep/z.mjs",
    "publish/a/notes.txt",
  ]);
  assert.ok(!report.orphan_assets.some(f => f.endsWith(".map")));
});

test("missing publish directory yields empty orphan list", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "nopub-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, "federation-release.json"),
    JSON.stringify({ containers: [] }));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
  assert.deepEqual(report.orphan_assets, []);
  assert.equal(report.ok, true);
});
