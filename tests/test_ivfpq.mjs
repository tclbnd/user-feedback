import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { searchIvfpq } from "../src/ivfpq.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("flat L2 nbits=8 single-list search returns exact squared L2 top-k", () => {
  const payload = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures/flat_l2_nb8.json"), "utf8"));
  const res = searchIvfpq(payload);
  assert.equal(res.valid, true);
  assert.equal(res.results.length, 1);
  assert.equal(res.results[0].total_scanned, 3);
  assert.deepEqual(
    res.results[0].hits.map((h) => [h.doc_id, h.score]),
    [
      ["doc_near", 0.5],
      ["doc_mid", 2.25],
    ]
  );
});

test("CLI outputs JSON array for valid fixture", () => {
  const out = execFileSync(process.execPath, [path.join(ROOT, "bin/ivfpq-search.mjs"), "fixtures/flat_l2_nb8.json"], {
    cwd: ROOT,
    encoding: "utf8",
  });
  const arr = JSON.parse(out);
  assert.equal(Array.isArray(arr), true);
  assert.equal(arr.length, 1);
  assert.equal(arr[0].valid, true);
  assert.equal(arr[0].name, "flat_l2_nb8");
});
