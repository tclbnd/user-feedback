import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");
const entry = "https://cdn.example.test/r/remoteEntry.js";

function run(config, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vl-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify(config));
  return JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
}

test("missing names and package names use (invalid) labels", (t) => {
  const report = run({
    hostShares: [{ version: "1.0.0" }, { package: "UPPER", version: "1.0.0" }],
    remotes: [
      { remoteEntry: entry },
      { name: "", remoteEntry: entry },
      { name: "r1", remoteEntry: entry, shared: [
        { requiredVersion: "1.0.0", singleton: true, strictVersion: true },
        { package: "", requiredVersion: "1.0.0", singleton: true, strictVersion: true },
      ] },
    ],
  }, t);
  assert.ok(report.federation_violations.includes("host:(invalid):invalid_pin"));
  assert.ok(report.federation_violations.includes("remote:(invalid):invalid_name"));
  assert.ok(report.federation_violations.includes("share:r1:(invalid):out_of_policy"));
});

test("isolated share without providedVersion is rejected", (t) => {
  const report = run({
    remotes: [{
      name: "iso", remoteEntry: entry, shareScope: "isolated:iso",
      shared: [
        { package: "w", requiredVersion: "^1.0.0", singleton: true, strictVersion: true },
        { package: "w", requiredVersion: "^1.0.0", singleton: true, strictVersion: true,
          providedVersion: "1.5.0" },
      ],
    }],
  }, t);
  const remote = report.config.remotes[0];
  assert.equal(remote.shared.length, 1);
  assert.equal(remote.shared[0].providedVersion, "1.5.0");
  assert.ok(report.federation_violations.includes("share:iso:w:out_of_policy"));
});

test("violation list is sorted and de-duplicated", (t) => {
  const report = run({
    remotes: [
      { name: "z", remoteEntry: "not-a-url" },
      { name: "a", remoteEntry: "not-a-url" },
      { name: "z2", remoteEntry: "not-a-url" },
    ],
  }, t);
  const v = report.federation_violations;
  assert.deepEqual(v, [...v].sort());
  assert.equal(new Set(v).size, v.length);
});
