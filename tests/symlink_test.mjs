import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

test("symlinked assets and paths are treated as invalid links", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "link-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "publish/a"), { recursive: true });
  fs.writeFileSync(path.join(dir, "secret-outside.txt"), "outside\n");
  fs.writeFileSync(path.join(dir, "publish/a/real.mjs"), "real\n");
  // symlink inside publish pointing outside
  fs.symlinkSync(path.join(dir, "secret-outside.txt"),
    path.join(dir, "publish/a/escape.mjs"));

  const release = {
    containers: [{
      name: "a",
      entry: { path: "publish/a/escape.mjs", integrity: "" },
      fragments: [],
    }],
  };
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify(release));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
  // symlink is not collected as a regular file, so the entry is missing
  assert.ok(report.broken_refs.some(r =>
    r.entry === "a#@entry" && r.ref === "publish/a/escape.mjs" && r.reason === "missing_file"));
  assert.ok(!report.orphan_assets.includes("publish/a/escape.mjs"));
  assert.ok(report.orphan_assets.includes("publish/a/real.mjs"));
});

test("absolute and traversing fragment paths are invalid", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "path-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "publish/a"), { recursive: true });
  fs.writeFileSync(path.join(dir, "publish/a/entry.js"), "e\n");
  fs.writeFileSync(path.join(dir, "publish/a/f.mjs"), "f\n");
  const release = {
    containers: [{
      name: "a",
      entry: { path: "publish/a/entry.js", integrity: "" },
      fragments: [
        { id: "ok", path: "publish/a/f.mjs", requires: [] },
        { id: "abs", path: "/etc/passwd", requires: [] },
        { id: "trav", path: "publish/a/../a/f.mjs", requires: [] },
        { id: "other", path: "publish/b/f.mjs", requires: [] },
        { id: "back", path: "publish/a\\f.mjs", requires: [] },
      ],
    }],
  };
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify(release));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
  const invalid = report.broken_refs.filter(r => r.reason === "invalid_path");
  const refs = invalid.map(r => r.ref);
  assert.ok(refs.includes("/etc/passwd"));
  assert.ok(refs.includes("publish/a/../a/f.mjs"));
  assert.ok(refs.includes("publish/b/f.mjs"));
  assert.ok(refs.includes("publish/a\\f.mjs"));
});
