import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");
const run = (mode, arg) => JSON.parse(execFileSync(process.execPath, [tool, mode, arg],
  { encoding: "utf8" }));

test("enumerates every simple cycle once, rotated and sorted", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cyc-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const mk = rel => {
    fs.mkdirSync(path.dirname(path.join(dir, rel)), { recursive: true });
    fs.writeFileSync(path.join(dir, rel), "x\n");
  };
  // graph: a#f1 -> b#f1 -> a#f1 (cycle 1), a#f1 -> c#f1 -> a#f1 (cycle 2),
  // b#f1 -> c#f1 -> b#f1 (cycle 3), plus a longer ring b->c->d->b
  for (const n of ["a", "b", "c", "d"]) mk(`publish/${n}/f.mjs`);
  for (const n of ["a", "b", "c", "d"]) mk(`publish/${n}/remoteEntry.js`);
  const containers = ["a", "b", "c", "d"].map(n => ({
    name: n,
    entry: { path: `publish/${n}/remoteEntry.js`, integrity: "" },
    fragments: [{ id: "f1", path: `publish/${n}/f.mjs`, requires: [] }],
  }));
  const byName = Object.fromEntries(containers.map(c => [c.name, c]));
  byName.a.fragments[0].requires = ["b#f1", "c#f1"];
  byName.b.fragments[0].requires = ["a#f1", "c#f1", "d#f1"];
  byName.c.fragments[0].requires = ["a#f1", "b#f1"];
  byName.d.fragments[0].requires = ["b#f1"];
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({ containers }));
  const report = run("audit", dir);
  assert.deepEqual(report.import_cycles, [
    ["a#f1", "b#f1", "a#f1"],
    ["a#f1", "b#f1", "c#f1", "a#f1"],
    ["a#f1", "c#f1", "a#f1"],
    ["a#f1", "c#f1", "b#f1", "a#f1"],
    ["b#f1", "c#f1", "b#f1"],
    ["b#f1", "d#f1", "b#f1"],
  ]);
});
