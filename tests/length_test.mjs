import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function run(remotes, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "len-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify({ remotes }));
  return JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
}
const entry = "https://cdn.example.test/r/remoteEntry.js";

test("name and mount key length cap at 64 chars", (t) => {
  const ok64 = "a".repeat(64);
  const bad65 = "b".repeat(65);
  const report = run([
    { name: ok64, remoteEntry: entry, mountKey: ok64 },
    { name: bad65, remoteEntry: entry },
    { name: "key65", remoteEntry: entry, mountKey: bad65 },
    { name: "1start", remoteEntry: entry },
    { name: "with.dot", remoteEntry: entry },
    { name: "with space", remoteEntry: entry },
    { name: "ok-name_1", remoteEntry: entry },
  ], t);
  const kept = report.config.remotes.map(r => r.name);
  assert.deepEqual(kept, [ok64, "ok-name_1"]);
  assert.ok(report.federation_violations.includes(`remote:${bad65}:invalid_name`));
  assert.ok(report.federation_violations.includes("remote:key65:unsafe_mount"));
});
