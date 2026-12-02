import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { IvfpqError, decodeBase64Strict, searchIvfpq } from "../src/ivfpq.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FIXTURE = (name) => JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", name), "utf8"));
const b64 = (bytes) => Buffer.from(bytes).toString("base64");

function hitsOf(result, queryIndex = 0) {
  return result.results[queryIndex].hits.map((h) => [h.doc_id, h.list_id, h.score]);
}

// ---------------------------------------------------------------------------
// Baseline regression: flat nbits=8 L2 single list (pre-existing coverage)
// ---------------------------------------------------------------------------

test("flat L2 nbits=8 single-list search returns exact squared L2 top-k", () => {
  const payload = FIXTURE("flat_l2_nb8.json");
  const res = searchIvfpq(payload);
  assert.equal(res.valid, true);
  assert.equal(res.results.length, 1);
  assert.equal(res.results[0].total_scanned, 3);
  assert.deepEqual(hitsOf(res), [
    ["doc_near", 0, 0.5],
    ["doc_mid", 0, 2.25],
  ]);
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

// ---------------------------------------------------------------------------
// Acceptance fixture: residual + IP + nbits=4 + multi-list coarse probing
// Golden values are hand-computed Faiss-style IVF-PQ ADC results:
//   residual table vector = q - centroid; IP score = ADC sum + q . centroid
// ---------------------------------------------------------------------------

test("residual_ip_nb4: multi-list truncation, 4-bit nibbles, residual ADC + IP bias", () => {
  const res = searchIvfpq(FIXTURE("residual_ip_nb4.json"));
  assert.equal(res.valid, true);
  assert.equal(res.error, null);
  assert.equal(res.metric, "IP");
  assert.equal(res.by_residual, true);
  assert.deepEqual([res.d, res.M, res.nbits, res.nlist, res.nprobe], [6, 3, 4, 4, 2]);
  assert.equal(res.results.length, 2);

  const [qPos, qAlt] = res.results;

  assert.equal(qPos.query_id, "q_pos");
  assert.equal(qPos.total_scanned, 5); // list 0 has 2 docs + list 1 has 3
  assert.deepEqual(qPos.probed_lists, [
    { list_id: 0, coarse_score: 4, scanned: 2 },
    { list_id: 1, coarse_score: 1.5, scanned: 3 },
  ]);
  // top_k=4 drops b2 (score 0.875); b0/b1 share codes and tie on score,
  // resolved by doc_id codepoint ascending (b0 before b1).
  assert.deepEqual(hitsOf(res, 0), [
    ["a0", 0, 3.875],
    ["a1", 0, 3.5],
    ["b0", 1, 2.625],
    ["b1", 1, 2.625],
  ]);

  assert.equal(qAlt.query_id, "q_alt");
  assert.equal(qAlt.total_scanned, 2); // probed empty list 2 contributes 0
  assert.deepEqual(qAlt.probed_lists, [
    { list_id: 3, coarse_score: 4, scanned: 2 },
    { list_id: 2, coarse_score: 2, scanned: 0 },
  ]);
  // q_alt - c3 = [-0.5,0,0,-1,0,0]; the negative residual flips the c0/c1
  // order relative to a full-query IP table.
  assert.deepEqual(hitsOf(res, 1), [
    ["c1", 3, 3.9375],
    ["c0", 3, 3.3125],
  ]);
});

test("CLI succeeds on the residual_ip_nb4 acceptance fixture (exit 0)", () => {
  const out = execFileSync(
    process.execPath,
    [path.join(ROOT, "bin/ivfpq-search.mjs"), "fixtures/residual_ip_nb4.json"],
    { cwd: ROOT, encoding: "utf8" }
  );
  const arr = JSON.parse(out);
  assert.equal(arr.length, 1);
  assert.equal(arr[0].valid, true);
  assert.equal(arr[0].name, "residual_ip_nb4");
  assert.equal(arr[0].results[0].hits[0].doc_id, "a0");
  assert.equal(arr[0].results[1].hits[0].doc_id, "c1");
});

// ---------------------------------------------------------------------------
// Strict Base64 decoding (also used for codes_b64 / codebooks_f32_b64)
// ---------------------------------------------------------------------------

test("decodeBase64Strict handles padded/unpadded canonical forms and rejects junk", () => {
  assert.deepEqual([...decodeBase64Strict("SQWsCA==", "codes")], [0x49, 0x05, 0xac, 0x08]);
  assert.deepEqual([...decodeBase64Strict("8w6xAg==", "codes")], [0xf3, 0x0e, 0xb1, 0x02]);
  assert.deepEqual([...decodeBase64Strict("7w/vDxAC", "codes")], [0xef, 0x0f, 0xef, 0x0f, 0x10, 0x02]);
  assert.deepEqual([...decodeBase64Strict("", "codes")], []);

  assert.throws(() => decodeBase64Strict("@@@", "codes"), IvfpqError);
  assert.throws(() => decodeBase64Strict("A=BC", "codes"), /padding/);
  assert.throws(() => decodeBase64Strict("SR", "codes"), /non-canonical/);
  assert.throws(() => decodeBase64Strict(123, "codes"), /Base64 string/);
});

// ---------------------------------------------------------------------------
// 4-bit little-endian nibble decoding, isolated from residual/coarse logic
// ---------------------------------------------------------------------------

function nb4Case(overrides = {}) {
  const d = 2;
  const M = 2;
  const nbits = 4;
  const ksub = 16;
  const dsub = 1;
  const codebooks = [];
  for (let m = 0; m < M; m++) {
    const rows = [];
    for (let k = 0; k < ksub; k++) rows.push([m === 0 ? k : 10 + k]);
    codebooks.push(rows);
  }
  return {
    name: "nb4-nibbles",
    d, M, nbits,
    metric: "L2",
    by_residual: false,
    nprobe: 1,
    top_k: 2,
    coarse_centroids: [[0, 0]],
    codebooks,
    invlists: [{ list_id: 0, doc_ids: ["nib"], codes_b64: b64([0x73]) }],
    queries: [{ query_id: "q", vector: [0, 0] }],
    ...overrides,
  };
}

test("nbits=4 decodes low nibble before high nibble per byte (LE packing)", () => {
  const res = searchIvfpq(nb4Case());
  // byte 0x73 -> code m0 = 0x3 = 3 (cb0[3]=3 -> 9), code m1 = 0x7 = 7
  // (cb1[7] = 17 -> 289); total squared L2 ADC = 298.
  // A big-endian nibble decode would yield [7,3] -> 218.
  assert.deepEqual(hitsOf(res), [["nib", 0, 298]]);
});

test("nbits=4 M=3 packs three nibbles across two bytes (odd M)", () => {
  // d=6, M=3, dsub=2. Codebook rows: cb[m][k] = [m+1, k], so for a zero
  // query the ADC contribution of code c_m is (m+1)^2 + c_m^2.
  const d = 6;
  const M = 3;
  const nbits = 4;
  const ksub = 16;
  const dsub = 2;
  const codebooks = Array.from({ length: M }, (_, m) =>
    Array.from({ length: ksub }, (_, k) => [m + 1, k])
  );
  // doc m3a codes [9,4,5] -> packed bytes [0x49,0x05];
  // doc m3b codes [12,10,8] -> packed bytes [0xac,0x08].
  const res = searchIvfpq({
    name: "nb4-m3",
    d, M, nbits, metric: "L2", by_residual: false, nprobe: 1, top_k: 2,
    coarse_centroids: [new Array(d).fill(0)],
    codebooks,
    invlists: [{ list_id: 0, doc_ids: ["m3a", "m3b"], codes_b64: b64([0x49, 0x05, 0xac, 0x08]) }],
    queries: [{ query_id: "q", vector: new Array(d).fill(0) }],
  });
  // m3a: (1+81) + (4+16) + (9+25) = 82 + 20 + 34 = 136
  // m3b: (1+144) + (4+100) + (9+64) = 145 + 104 + 73 = 322
  assert.deepEqual(hitsOf(res), [
    ["m3a", 0, 136],
    ["m3b", 0, 322],
  ]);
});

// ---------------------------------------------------------------------------
// Residual ADC L2: the table query must be q - centroid of the probed list
// ---------------------------------------------------------------------------

test("by_residual L2 builds the ADC table from q minus the list centroid", () => {
  const d = 2;
  const M = 1;
  const nbits = 4;
  const ksub = 16;
  const dsub = 2;
  const codebooks = [Array.from({ length: ksub }, (_, k) => [k === 1 ? 1 : 0, 0])];
  const res = searchIvfpq({
    name: "residual-l2",
    d, M, nbits, metric: "L2", by_residual: true, nprobe: 1, top_k: 2,
    coarse_centroids: [[1, 0]],
    codebooks,
    invlists: [{ list_id: 0, doc_ids: ["code0", "code1"], codes_b64: b64([0x00, 0x01]) }],
    queries: [{ query_id: "q", vector: [2, 0] }],
  });
  // residual q-c = [1,0]; code1 reconstructs [1,0] -> distance 0;
  // code0 reconstructs [0,0] -> distance 1.
  assert.deepEqual(hitsOf(res), [
    ["code1", 0, 0],
    ["code0", 0, 1],
  ]);
});

test("by_residual=false L2 scores against the raw query (no centroid term)", () => {
  const res = searchIvfpq(nb4Case({
    coarse_centroids: [[5, 5]], // centroid must not affect non-residual ADC
    queries: [{ query_id: "q", vector: [0, 0] }],
  }));
  assert.deepEqual(hitsOf(res), [["nib", 0, 298]]);
  assert.equal(res.results[0].probed_lists[0].coarse_score, 50); // ||[0,0]-[5,5]||^2
});

// ---------------------------------------------------------------------------
// Coarse probing: nprobe truncation, metric direction and tie-breaks
// ---------------------------------------------------------------------------

function probeCase(overrides = {}) {
  const d = 2;
  const M = 1;
  const nbits = 4;
  const ksub = 16;
  const dsub = 2;
  return {
    name: "probe",
    d, M, nbits,
    metric: "L2",
    by_residual: false,
    nprobe: 2,
    top_k: 5,
    coarse_centroids: [[0, 0], [10, 0], [-10, 0], [5, 0]],
    codebooks: [Array.from({ length: ksub }, () => [0, 0])],
    invlists: [0, 1, 2, 3].map((lid) => ({
      list_id: lid,
      doc_ids: [`d${lid}`],
      codes_b64: b64([0]), // code 0 -> zero PQ centroid
    })),
    queries: [{ query_id: "q", vector: [1, 0] }],
    ...overrides,
  };
}

test("coarse probing truncates to nprobe: L2 ascending", () => {
  const res = searchIvfpq(probeCase());
  // coarse L2 to q=[1,0]: lid0=1, lid3=16, lid1=81, lid2=121
  assert.deepEqual(res.results[0].probed_lists.map((p) => p.list_id), [0, 3]);
  assert.deepEqual(res.results[0].probed_lists.map((p) => p.coarse_score), [1, 16]);
  assert.equal(res.results[0].total_scanned, 2);
  // non-residual L2 ADC against all-zero codebook = ||q||^2 = 1 for both docs
  assert.deepEqual(hitsOf(res), [
    ["d0", 0, 1],
    ["d3", 3, 1],
  ]);
});

test("coarse probing truncates to nprobe: IP descending with list_id tie-break", () => {
  const res = searchIvfpq(probeCase({ metric: "IP" }));
  // coarse IP q.c: lid1=10, lid3=5, lid0=0, lid2=-10
  assert.deepEqual(res.results[0].probed_lists.map((p) => p.list_id), [1, 3]);
  assert.deepEqual(res.results[0].probed_lists.map((p) => p.coarse_score), [10, 5]);
  // IP score = residual/raw ADC (0) + coarse cluster bias q.c
  assert.deepEqual(hitsOf(res), [
    ["d1", 1, 10],
    ["d3", 3, 5],
  ]);
});

test("coarse IP ties break by list_id ascending and nprobe clamps to nlist", () => {
  const res = searchIvfpq(probeCase({
    metric: "IP",
    nprobe: 2,
    coarse_centroids: [[0, 0], [10, 0], [0, 0]],
    invlists: [0, 1, 2].map((lid) => ({ list_id: lid, doc_ids: [`d${lid}`], codes_b64: b64([0]) })),
  }));
  // scores: lid1=10; lid0=0 and lid2=0 tie -> list_id asc picks lid0 for slot 2
  assert.equal(res.nprobe, 2);
  assert.deepEqual(res.results[0].probed_lists.map((p) => p.list_id), [1, 0]);

  const clamped = searchIvfpq(probeCase({ nprobe: 99 }));
  assert.equal(clamped.nprobe, 4);
  assert.equal(clamped.results[0].probed_lists.length, 4);
});

test("candidate ordering ties by doc_id codepoint then list_id", () => {
  const base = probeCase({
    nprobe: 4,
    top_k: 10,
    coarse_centroids: [[0, 0], [0, 0]],
    invlists: [
      { list_id: 0, doc_ids: ["zebra"], codes_b64: b64([0]) },
      { list_id: 1, doc_ids: ["alpha"], codes_b64: b64([0]) },
    ],
    queries: [{ query_id: "q", vector: [0, 0] }],
  });
  const res = searchIvfpq(base);
  // L2 scores all 0 -> doc_id codepoint order: alpha (list 1) before zebra (list 0)
  assert.deepEqual(res.results[0].hits.map((h) => [h.doc_id, h.list_id]), [
    ["alpha", 1],
    ["zebra", 0],
  ]);

  // Same doc_id in two lists -> list_id ascending is the final tie-break.
  const sameId = searchIvfpq(probeCase({
    nprobe: 4,
    top_k: 10,
    coarse_centroids: [[0, 0], [0, 0]],
    invlists: [
      { list_id: 0, doc_ids: ["dup"], codes_b64: b64([0]) },
      { list_id: 1, doc_ids: ["dup"], codes_b64: b64([0]) },
    ],
    queries: [{ query_id: "q", vector: [0, 0] }],
  }));
  assert.deepEqual(sameId.results[0].hits.map((h) => h.list_id), [0, 1]);
});

// ---------------------------------------------------------------------------
// codebooks_f32_b64 layout for nbits=4 (little-endian float32 flat buffer)
// ---------------------------------------------------------------------------

test("codebooks_f32_b64 produces the same ADC scores as the array form (nbits=4)", () => {
  const d = 4;
  const M = 2;
  const nbits = 4;
  const ksub = 16;
  const dsub = 2;
  const nested = [];
  const flat = [];
  for (let m = 0; m < M; m++) {
    const rows = [];
    for (let k = 0; k < ksub; k++) {
      const row = [m * 10 + k * 0.25, k * 0.125];
      rows.push(row);
      flat.push(...row);
    }
    nested.push(rows);
  }
  const bytes = Buffer.from(new Float32Array(flat).buffer);
  const make = (codebooks) => ({
    name: "f32cb",
    d, M, nbits, metric: "L2", by_residual: false, nprobe: 1, top_k: 2,
    coarse_centroids: [[0, 0, 0, 0]],
    codebooks,
    codebooks_f32_b64: undefined,
    invlists: [{ list_id: 0, doc_ids: ["x", "y"], codes_b64: b64([0x73, 0x2a]) }],
    queries: [{ query_id: "q", vector: [1, 2, 3, 4] }],
  });
  const arrayRes = searchIvfpq(make(nested));
  const f32Input = make(null);
  delete f32Input.codebooks;
  f32Input.codebooks_f32_b64 = bytes.toString("base64");
  const f32Res = searchIvfpq(f32Input);
  assert.equal(f32Res.valid, true);
  assert.deepEqual(f32Res.results[0].hits.map((h) => h.doc_id), arrayRes.results[0].hits.map((h) => h.doc_id));
  for (let i = 0; i < arrayRes.results[0].hits.length; i++) {
    assert.ok(Math.abs(f32Res.results[0].hits[i].score - arrayRes.results[0].hits[i].score) < 1e-12);
  }
});

// ---------------------------------------------------------------------------
// Validation / guard rails
// ---------------------------------------------------------------------------

function validCase() {
  return {
    name: "valid",
    d: 2,
    M: 1,
    nbits: 4,
    metric: "L2",
    by_residual: false,
    nprobe: 1,
    top_k: 1,
    coarse_centroids: [[0, 0]],
    codebooks: [Array.from({ length: 16 }, () => [0, 0])],
    invlists: [{ list_id: 0, doc_ids: ["a"], codes_b64: b64([0]) }],
    queries: [{ query_id: "q", vector: [0, 0] }],
  };
}

const INVALID_CASES = [
  ["d not divisible by M", (c) => { c.d = 3; c.M = 2; }, /divisible/],
  ["d must be positive", (c) => { c.d = 0; }, /positive integer/],
  ["M must be positive", (c) => { c.M = -1; }, /"M" must be a positive integer/],
  ["nbits unsupported", (c) => { c.nbits = 6; }, /nbits/],
  ["nbits wrong type", (c) => { c.nbits = "8"; }, /nbits/],
  ["metric unsupported", (c) => { c.metric = "COSINE"; }, /metric/],
  ["by_residual wrong type", (c) => { c.by_residual = "yes"; }, /by_residual/],
  ["nprobe must be positive", (c) => { c.nprobe = 0; }, /nprobe/],
  ["top_k must be positive", (c) => { c.top_k = -3; }, /top_k/],
  ["coarse_centroids empty", (c) => { c.coarse_centroids = []; }, /coarse_centroids/],
  ["centroid wrong dimension", (c) => { c.coarse_centroids[0] = [0]; }, /exactly 2 finite numbers/],
  ["centroid non-finite", (c) => { c.coarse_centroids[0][0] = Number.NaN; }, /finite number/],
  ["codebooks top shape", (c) => { c.codebooks = []; }, /codebooks must have shape \[1\]\[16\]\[2\]/],
  ["codebooks k shape", (c) => { c.codebooks = [Array.from({ length: 15 }, () => [0, 0])]; }, /must contain exactly 16 entries/],
  ["codebooks dsub shape", (c) => { c.codebooks[0][0] = [0]; }, /must contain exactly 2 coordinates/],
  ["codebooks non-finite", (c) => { c.codebooks[0][0][0] = Number.POSITIVE_INFINITY; }, /codebooks\[0\]\[0\]\[0\] must be a finite number/],
  ["both codebook sources", (c) => { c.codebooks_f32_b64 = b64(new Array(128).fill(0)); }, /exactly one codebook source/],
  ["no codebook source", (c) => { delete c.codebooks; }, /exactly one codebook source/],
  ["f32 codebook byte length", (c) => { delete c.codebooks; c.codebooks_f32_b64 = "AA=="; }, /expected 128/],
  ["invlists count", (c) => { c.invlists = []; }, /exactly 1 entries/],
  ["list_id out of range", (c) => { c.invlists[0].list_id = 1; }, /list_id \(1\) must be an integer in \[0, 0\]/],
  ["duplicate list_id", (c) => {
    c.coarse_centroids = [[0, 0], [1, 1]];
    c.invlists = [
      { list_id: 0, doc_ids: ["a"], codes_b64: b64([0]) },
      { list_id: 0, doc_ids: ["b"], codes_b64: b64([0]) },
    ];
  }, /duplicate list_id 0/],
  ["doc_ids entry not string", (c) => { c.invlists[0].doc_ids = [1]; }, /doc_ids\[0\] must be a string/],
  ["code byte length mismatch", (c) => { c.invlists[0].doc_ids = ["a", "b"]; }, /inverted-code byte length 1 does not match/],
  ["codes_b64 malformed", (c) => { c.invlists[0].codes_b64 = "@@"; }, /invalid Base64 character/],
  ["queries empty", (c) => { c.queries = []; }, /queries.*non-empty array/],
  ["query vector wrong dimension", (c) => { c.queries[0].vector = [0]; }, /queries\[0\]\.vector must be an array of exactly 2/],
  ["query vector non-finite", (c) => { c.queries[0].vector[1] = Number.NaN; }, /queries\[0\]\.vector\[[1]\] must be a finite number/],
];

test("invalid inputs throw IvfpqError with actionable messages", () => {
  for (const [label, mutate, pattern] of INVALID_CASES) {
    const input = validCase();
    mutate(input);
    assert.throws(
      () => searchIvfpq(input),
      (error) => error instanceof IvfpqError && pattern.test(error.message),
      label
    );
  }
  assert.throws(() => searchIvfpq(null), /Input must be a JSON object/);
  assert.throws(() => searchIvfpq([]), /Input must be a JSON object/);
});

test("CLI emits valid:false and exits 1 for an invalid case", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ivfpq-invalid-"));
  const file = path.join(dir, "bad-case.json");
  fs.writeFileSync(file, JSON.stringify({ ...validCase(), nbits: 6 }), "utf8");
  const run = spawnSync(process.execPath, [path.join(ROOT, "bin/ivfpq-search.mjs"), file], { encoding: "utf8" });
  assert.equal(run.status, 1);
  const arr = JSON.parse(run.stdout);
  assert.equal(arr.length, 1);
  assert.equal(arr[0].valid, false);
  assert.match(arr[0].error, /nbits/);
  assert.deepEqual(arr[0].results, []);
});

test("CLI with no arguments exits 2 with usage", () => {
  const run = spawnSync(process.execPath, [path.join(ROOT, "bin/ivfpq-search.mjs")], { cwd: ROOT, encoding: "utf8" });
  assert.equal(run.status, 2);
  assert.match(run.stderr, /Usage: node bin\/ivfpq-search\.mjs/);
});

test("CLI aggregates multiple files and keeps argument order", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ivfpq-multi-"));
  const bad = path.join(dir, "bad.json");
  fs.writeFileSync(bad, JSON.stringify({ ...validCase(), metric: "BOGUS" }), "utf8");
  const run = spawnSync(
    process.execPath,
    [path.join(ROOT, "bin/ivfpq-search.mjs"), "fixtures/flat_l2_nb8.json", bad],
    { cwd: ROOT, encoding: "utf8" }
  );
  assert.equal(run.status, 1);
  const arr = JSON.parse(run.stdout);
  assert.equal(arr.length, 2);
  assert.equal(arr[0].name, "flat_l2_nb8");
  assert.equal(arr[0].valid, true);
  assert.equal(arr[1].valid, false);
  assert.match(arr[1].error, /metric/);
});
