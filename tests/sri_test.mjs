import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

test("SRI prefixes, weak/missing handling and mismatch detection", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sri-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "publish/c"), { recursive: true });
  const body = algo => `file-${algo}\n`;
  const write = (name, content) =>
    fs.writeFileSync(path.join(dir, `publish/c/${name}`), content);
  write("entry.js", body("entry"));
  write("strong.mjs", body("strong"));
  write("weak.mjs", body("weak"));
  write("broken.mjs", body("broken"));
  write("unknown.mjs", body("unknown"));
  write("missing-prefix.mjs", body("np"));

  const digest = (algo, content) =>
    `${algo}-${crypto.createHash(algo).update(content).digest("base64")}`;
  const release = {
    containers: [{
      name: "c",
      // entry requires sha384/512; give it a correct sha384
      entry: { path: "publish/c/entry.js", integrity: digest("sha384", body("entry")) },
      fragments: [
        { id: "strong", path: "publish/c/strong.mjs", critical: false,
          integrity: digest("sha256", body("strong")) },
        { id: "weak", path: "publish/c/weak.mjs", critical: true,
          integrity: digest("sha256", body("weak")) },
        { id: "broken", path: "publish/c/broken.mjs", critical: true,
          integrity: digest("sha512", "different content\n") },
        { id: "unknown", path: "publish/c/unknown.mjs", critical: true,
          integrity: "md5-" + crypto.createHash("md5").update(body("unknown")).digest("base64") },
        { id: "np", path: "publish/c/missing-prefix.mjs", critical: true },
      ],
    }],
  };
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify(release));
  const report = JSON.parse(execFileSync(process.execPath, [tool, "audit", dir],
    { encoding: "utf8" }));
  const key = f => `${f.entry}|${f.file}|${f.reason}`;
  const got = new Set(report.sri_failures.map(key));
  assert.ok(got.has("c#weak|publish/c/weak.mjs|weak_or_missing_sri"));
  assert.ok(got.has("c#unknown|publish/c/unknown.mjs|weak_or_missing_sri"));
  assert.ok(got.has("c#np|publish/c/missing-prefix.mjs|weak_or_missing_sri"));
  assert.ok(got.has("c#broken|publish/c/broken.mjs|mismatch"));
  // non-critical sha256 is acceptable, and the correct entry produces nothing
  assert.ok(![...got].some(g => g.includes("strong.mjs")));
  assert.ok(![...got].some(g => g.includes("entry.js")));
});
