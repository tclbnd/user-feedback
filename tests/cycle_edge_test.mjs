import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function auditGraph(edges, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ce-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const names = new Set();
  for (const [from, to] of edges) { names.add(from.split("#")[0]); names.add(to.split("#")[0]); }
  const containers = [];
  for (const name of [...names].sort()) {
    fs.mkdirSync(path.join(dir, `publish/${name}`), { recursive: true });
    fs.writeFileSync(path.join(dir, `publish/${name}/e.js`), "e\n");
    const requiresByFrag = new Map();
    for (const [from, to] of edges) {
      if (from.split("#")[0] !== name) continue;
      const id = from.split("#")[1];
      if (!requiresByFrag.has(id)) requiresByFrag.set(id, []);
      requiresByFrag.get(id).push(to);
    }
    const fragments = [...requiresByFrag.entries()].map(([id, requires]) => {
      const p = `publish/${name}/${id}.mjs`;
      fs.writeFileSync(path.join(dir, p), "f\n");
      return { id, path: p, requires };
    });
    containers.push({
      name,
      entry: { path: `publish/${name}/e.js`, integrity: "" },
      fragments,
    });
  }
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({ containers }));
  return JSON.parse(execFileSync(process.execPath, [tool, "audit", dir], { encoding: "utf8" }));
}

test("mutual two-container dependency and self loop each reported once", (t) => {
  const report = auditGraph([
    ["a#f1", "b#f1"],
    ["b#f1", "a#f1"],
    ["a#f2", "a#f2"],
  ], t);
  assert.deepEqual(report.import_cycles, [
    ["a#f1", "b#f1", "a#f1"],
    ["a#f2", "a#f2"],
  ]);
});

test("acyclic dependency graph reports no cycles", (t) => {
  const report = auditGraph([
    ["a#f1", "b#f1"],
    ["b#f1", "c#f1"],
  ], t);
  assert.deepEqual(report.import_cycles, []);
});
