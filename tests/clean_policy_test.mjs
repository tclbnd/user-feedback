import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function runClean(config, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clean-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify(config));
  return JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
}

const entry = n => `https://cdn.example.test/${n}/remoteEntry.js`;

test("version range matching against host pins and major-version boundaries", (t) => {
  const hostShares = [
    { package: "react", version: "18.3.1" },
    { package: "lib-x", version: "0.4.2" },
    { package: "lib-y", version: "0.0.7" },
  ];
  const mk = (name, pkg, requiredVersion, extra = {}) => ({
    name, remoteEntry: entry(name), shareScope: "default",
    shared: [{ package: pkg, requiredVersion, singleton: true, strictVersion: true, ...extra }],
  });
  const report = runClean({
    hostShares,
    remotes: [
      mk("r1", "react", "18.3.1"),
      mk("r2", "react", "^18.0.0"),
      mk("r3", "react", "~18.3.0"),
      mk("r4", "react", "^19.0.0"),
      mk("r5", "react", "~18.2.9"),
      mk("r6", "react", "18.3.1", { providedVersion: "18.3.1" }),
      mk("r7", "react", "18.3.1", { providedVersion: "17.0.0" }),
      mk("r8", "lib-x", "^0.4.0"),
      mk("r9", "lib-x", "^0.5.0"),
      mk("r10", "lib-y", "^0.0.7"),
      mk("r11", "lib-y", "^0.0.6"),
      mk("r12", "react", "18.3.1", { singleton: false, strictVersion: true }),
      mk("r13", "react", "18.3.1", { singleton: true, strictVersion: false }),
    ],
  }, t);
  const kept = Object.fromEntries(report.config.remotes.map(r => [r.name, r]));
  assert.ok(kept.r1 && kept.r1.shared.length === 1);
  assert.ok(kept.r2 && kept.r2.shared.length === 1);
  assert.ok(kept.r3 && kept.r3.shared.length === 1);
  assert.equal(kept.r4.shared.length, 0);
  assert.equal(kept.r5.shared.length, 0);
  assert.equal(kept.r6.shared.length, 1);
  assert.equal(kept.r7.shared.length, 0);
  assert.equal(kept.r8.shared.length, 1);
  assert.equal(kept.r9.shared.length, 0); // 0.x caret cannot cross minor
  assert.equal(kept.r10.shared.length, 1);
  assert.equal(kept.r11.shared.length, 0); // 0.0.x caret pinned to patch
  assert.equal(kept.r12.shared.length, 0);
  assert.equal(kept.r13.shared.length, 0);
});

test("isolated scopes match own providedVersion and cannot borrow others' scope", (t) => {
  const report = runClean({
    hostShares: [{ package: "react", version: "18.3.1" }],
    remotes: [
      {
        name: "iso", remoteEntry: entry("iso"), shareScope: "isolated:iso",
        shared: [
          { package: "widget", requiredVersion: "^2.1.0", singleton: true,
            strictVersion: true, providedVersion: "2.1.9" },
          { package: "widget", requiredVersion: "^2.1.0", singleton: true,
            strictVersion: true, providedVersion: "3.0.0" },
        ],
      },
      { name: "iso2", remoteEntry: entry("iso2"), shareScope: "isolated:iso" },
      { name: "iso3", remoteEntry: entry("iso3"), shareScope: "isolated:iso3",
        shared: [{ package: "react", requiredVersion: "18.3.1", singleton: true,
          strictVersion: true, providedVersion: "18.3.1" }] },
    ],
  }, t);
  const byName = Object.fromEntries(report.config.remotes.map(r => [r.name, r]));
  assert.equal(byName.iso.shared.length, 1);
  assert.equal(byName.iso.shared[0].providedVersion, "2.1.9");
  assert.equal(byName.iso2, undefined); // foreign scope rejected
  // isolated remote declaring host package with its own provided version is fine
  assert.equal(byName.iso3.shared.length, 1);
  assert.ok(report.federation_violations.includes("remote:iso2:foreign_scope"));
});

test("prototype reserved keys are recursively removed and counted", (t) => {
  const report = runClean({
    hostShares: [],
    remotes: [{
      name: "ok", remoteEntry: entry("ok"),
      nested: { constructor: { x: 1 }, keep: 2, prototype: 3 },
      shared: [{ "package": "p", "__proto__": 2 }],
    }],
  }, t);
  const remote = report.config.remotes[0];
  assert.equal(Object.hasOwn(remote, "__proto__"), false);
  assert.deepEqual(remote.nested, { keep: 2 });
  assert.equal(report.removed_keys, 2);
});

test("mount keys colliding with reserved or global names are rejected; duplicates too", (t) => {
  const report = runClean({
    remotes: [
      { name: "a", remoteEntry: entry("a"), mountKey: "same" },
      { name: "b", remoteEntry: entry("b"), mountKey: "same" },
      { name: "c", remoteEntry: entry("c"), mountKey: "window" },
      { name: "d", remoteEntry: entry("d"), mountKey: "constructor" },
      { name: "e", remoteEntry: entry("e"), mountKey: "1bad" },
      { name: "f", remoteEntry: entry("f"), mountKey: "fineKey" },
    ],
  }, t);
  const kept = report.config.remotes.map(r => r.name);
  assert.deepEqual(kept, ["a", "f"]);
  for (const code of [
    "remote:b:unsafe_mount", "remote:c:unsafe_mount",
    "remote:d:unsafe_mount", "remote:e:unsafe_mount",
  ]) {
    assert.ok(report.federation_violations.includes(code), code);
  }
});

test("non-string mount fields are cleared and counted", (t) => {
  const report = runClean({
    remotes: [{
      name: "a", remoteEntry: entry("a"),
      mountMarkup: 42, mountStyles: { color: "red" },
    }],
  }, t);
  assert.equal(report.config.remotes[0].mountMarkup, "");
  assert.equal(report.config.remotes[0].mountStyles, "");
  assert.equal(report.sanitized_mounts, 2);
});
