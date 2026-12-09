import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import { cleanHooks, auditDist, sanitizeTemplate, decodeVlq } from "../hookguard.mjs";

const BIN = path.resolve("hookguard.mjs");
function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}
function tmpd(name) {
  return fs.mkdtempSync(path.join(os.tmpdir(), name));
}
const B64C = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function vlqEncode(values) {
  let out = "";
  for (const vv of values) {
    let n = vv < 0 ? ((-vv) << 1) | 1 : vv << 1;
    do {
      let digit = n & 31;
      n >>= 5;
      if (n > 0) digit |= 32;
      out += B64C[digit];
    } while (n > 0);
  }
  return out;
}
function sri(alg, b) { return alg + "-" + crypto.createHash(alg).update(b).digest("base64"); }

// ---------------- clean: SSRF targets ----------------
test("ssrf target variants are blocked", () => {
  const bad = [
    "http://partner.test/hook",
    "https://localhost/x",
    "https://host.local/x",
    "https://svc.internal:8080/x",
    "https://0.0.0.0/",
    "https://127.0.0.1/",
    "https://10.0.5.7/x",
    "https://169.254.169.254/latest/meta-data",
    "https://192.168.1.10/x",
    "https://172.16.0.1/x",
    "https://172.31.255.255/x",
    "https://[::1]/x",
    "https://[fc00::1]/x",
    "https://[fd12::]/x",
    "https://[fe80::1]/x",
    "https://user:pass@partner.test/x",
    "https://partner.test/back\\slash",
    "ftp://partner.test/x",
    "",
  ];
  for (const u of bad) {
    const r = cleanHooks({ subscriptions: [{ id: "a", targetUrl: u }] });
    assert.equal(r.config.subscriptions.length, 0, "should block " + JSON.stringify(u));
    assert.equal(r.blocked_ssrf, 1);
    assert.deepEqual(r.hook_violations, ["sub:a:unsafe_target_url"]);
  }
});

test("public https targets survive; adjacent ranges pass", () => {
  const good = [
    "https://hooks.public.test/billing",
    "https://172.32.0.1/x",
    "https://192.167.0.1/x",
    "https://11.0.0.1/x",
    "https://partner.test:8443/path?q=1#f",
  ];
  for (const u of good) {
    const r = cleanHooks({ subscriptions: [{ id: "a", targetUrl: u, signingSecret: "vault:k/x" }] });
    assert.equal(r.config.subscriptions.length, 1, "should pass " + u);
  }
});

test("redirect and timeout convergence on retained subs", () => {
  const r = cleanHooks({ subscriptions: [
    { id: "a", targetUrl: "https://p.test/x", followRedirects: true, timeoutMs: 60000 },
    { id: "b", targetUrl: "https://p.test/x", timeoutMs: 10 },
    { id: "c", targetUrl: "https://p.test/x", timeoutMs: "NaNbad" },
    { id: "d", targetUrl: "https://p.test/x", timeoutMs: 3000 },
  ] });
  const [a, b, c, d] = r.config.subscriptions;
  assert.equal(a.followRedirects, false);
  assert.equal(a.timeoutMs, 10000);
  assert.equal(b.timeoutMs, 500);
  assert.equal(c.timeoutMs, 500);
  assert.equal(d.timeoutMs, 3000);
  assert.equal(r.blocked_ssrf, 4);
  assert.ok(r.hook_violations.includes("sub:a:redirect_enabled"));
  assert.ok(r.hook_violations.includes("sub:a:unsafe_timeout"));
  assert.ok(r.hook_violations.includes("sub:b:unsafe_timeout"));
});

test("removed subscription does not accumulate further counts", () => {
  const r = cleanHooks({ subscriptions: [{
    id: "a", targetUrl: "http://x.test", followRedirects: true,
    signingAlg: "none", headers: { Cookie: "c" },
  }] });
  assert.equal(r.blocked_ssrf, 1);
  assert.equal(r.blocked_header, 0);
  assert.equal(r.blocked_signing, 0);
});

// ---------------- clean: headers ----------------
test("restricted and CRLF headers removed per item", () => {
  const r = cleanHooks({ subscriptions: [{
    id: "a", targetUrl: "https://p.test/x",
    headers: {
      "X-Custom": "ok",
      "X-Forwarded-For": "1.2.3.4",
      Authorization: "Bearer t",
      Cookie: "c",
      "X-Forwarded-Host": "evil",
      "X-Real-Ip": "9.9.9.9",
      Host: "h",
      "Transfer-Encoding": "chunked",
      "Content-Length": "5",
      "Bad-Inject\r\nEvil": "v",
      "X-Evil": "v\r\nBcc: a@b.test",
      "X-Nul": "a\0b",
    },
  }] });
  assert.deepEqual(r.config.subscriptions[0].headers, { "X-Custom": "ok" });
  assert.equal(r.blocked_header, 11);
  assert.deepEqual(r.hook_violations.filter((v) => v.endsWith("unsafe_header")), ["sub:a:unsafe_header"]);
});

// ---------------- clean: signing ----------------
test("weak alg reset and secret redaction", () => {
  const r = cleanHooks({ subscriptions: [
    { id: "a", targetUrl: "https://p.test/x", signingAlg: "none" },
    { id: "b", targetUrl: "https://p.test/x", signingAlg: "HMAC-MD5", signingSecret: "short" },
    { id: "c", targetUrl: "https://p.test/x", signingAlg: "HMAC-SHA512", signingSecret: "x".repeat(40) },
    { id: "d", targetUrl: "https://p.test/x", signingAlg: "Ed25519", signingSecret: "env:HOOK_KEY" },
    { id: "e", targetUrl: "https://p.test/x", signingAlg: "HMAC-SHA256", signingSecret: "vault:hooks/e" },
  ] });
  const [a, b, c, d, e] = r.config.subscriptions;
  assert.equal(a.signingAlg, "HMAC-SHA256");
  assert.equal(a.signingSecret, "***REDACTED***");
  assert.equal(a.weakSecret, true);
  assert.equal(b.signingAlg, "HMAC-SHA256");
  assert.equal(b.weakSecret, true);
  assert.equal(c.signingSecret, "***REDACTED***");
  assert.equal(c.weakSecret, undefined);
  assert.equal(d.signingSecret, "env:HOOK_KEY");
  assert.equal(d.weakSecret, undefined);
  assert.equal(e.signingSecret, "vault:hooks/e");
  assert.equal(r.blocked_signing, 5);
  assert.ok(r.hook_violations.includes("sub:a:weak_signing_alg"));
  assert.ok(r.hook_violations.includes("sub:b:weak_signing_alg"));
  assert.ok(r.hook_violations.includes("sub:a:unsafe_secret"));
  assert.ok(!r.hook_violations.includes("sub:d:unsafe_secret"));
});

// ---------------- clean: XSS ----------------
test("xss sanitizer rules", () => {
  const cases = [
    ["<p>hi</p>", "<p>hi</p>", 0],
    ["<!-- c --!>", "", 1],
    ["<!-- c -->", "", 1],
    ["<?xml x?>a", "a", 1],
    ["<script>alert(1)</script><p>x</p>", "<p>x</p>", 1],
    ["<style>.a{}</style>", "", 1],
    ["<iframe src=x></iframe>", "", 1],
    ["<svg><svg onload=x>leak</svg></svg>", "", 1],
    ["<img src=x onerror=alert(1)>", "", 1],
    ['<a href="javascript:alert(1)">x</a>', "x", 2],
    ['<a href="&#106;avascript:alert(1)">x</a>', "x", 2],
    ['<a href="j a v\tascript:x">x</a>', "x", 2],
    ['<a href="data:text/html,x">x</a>', "x", 2],
    ['<a href="vbscript:x">x</a>', "x", 2],
    ['<a href="//evil.test/x">x</a>', "x", 2],
    ['<a href="https://safe.test/x">x</a>', '<a href="https://safe.test/x">x</a>', 0],
    ["<form></form>", "", 2],
    ["<textarea>x</textarea>", "", 1],
  ];
  for (const [input, wantOut, wantBlocked] of cases) {
    const r = sanitizeTemplate(input);
    assert.equal(r.out, wantOut, "input " + input);
    assert.equal(r.blocked, wantBlocked, "count " + input);
  }
});

test("clean xss count", () => {
  const r = cleanHooks({ subscriptions: [{
    id: "a", targetUrl: "https://p.test/x",
    previewTemplate: "<p>Event</p><svg><svg onload=x>leak</svg></svg><!-- c --!>",
  }] });
  assert.equal(r.blocked_xss, 2);
  assert.equal(r.config.subscriptions[0].previewTemplate, "<p>Event</p>");
});

test("violations sorted and deduped", () => {
  const r = cleanHooks({ subscriptions: [
    { id: "z", targetUrl: "https://p.test/x", signingAlg: "none" },
    { id: "a", targetUrl: "https://p.test/x", signingAlg: "none" },
  ] });
  const sorted = [...r.hook_violations].sort();
  assert.deepEqual(r.hook_violations, sorted);
  assert.deepEqual(new Set(r.hook_violations), new Set(["sub:a:weak_signing_alg", "sub:z:weak_signing_alg", "sub:a:unsafe_secret", "sub:z:unsafe_secret"]));
});

// ---------------- audit fixtures ----------------
function buildDist() {
  const d = tmpd("hk-verify-");
  const assets = path.join(d, "assets");
  fs.mkdirSync(path.join(assets, "nested"), { recursive: true });
  const dp = Buffer.from("export const d=1;\n");
  const h1 = Buffer.from("export const h1=1;\n");
  const h2 = Buffer.from("export const h2=2;\n");
  const s1 = Buffer.from("export const s1=1;\n");
  const s2 = Buffer.from("export const s2=2;\n");
  const orphan = Buffer.from("export const orphan=1;\n");
  fs.writeFileSync(path.join(assets, "dispatcher.js"), dp);
  fs.writeFileSync(path.join(assets, "events.json"), JSON.stringify({ events: ["order.created", "user.updated"] }));
  fs.writeFileSync(path.join(assets, "h1.js"), h1);
  fs.writeFileSync(path.join(assets, "h2.js"), h2);
  fs.writeFileSync(path.join(assets, "s1.js"), s1);
  fs.writeFileSync(path.join(assets, "s2.js"), s2);
  fs.writeFileSync(path.join(assets, "orphan.mjs"), orphan);
  fs.writeFileSync(path.join(assets, "nested", "deep.json"), JSON.stringify({}));
  return { d, dp, h1, h2, s1, s2 };
}

test("audit: orphans recursive + broken refs + unknown events", () => {
  const { d, dp, h1, s1 } = buildDist();
  try {
    fs.writeFileSync(path.join(d, "hook-manifest.json"), JSON.stringify({
      dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri("sha384", dp) },
      eventSchemaFile: "assets/events.json",
      handlers: {
        h1: { file: "assets/h1.js", events: ["order.created", "ghost.event"], imports: ["s1", "missingDep"], integrity: sri("sha384", h1) },
        hx: { file: "assets/gone.js", events: [], imports: [], integrity: sri("sha384", Buffer.from("x")) },
      },
      shared: { s1: { file: "assets/s1.js", isCritical: true, imports: ["goneShared"], integrity: sri("sha384", s1) } },
    }));
    const r = auditDist(d);
    assert.deepEqual(r.orphan_assets, ["assets/h2.js", "assets/nested/deep.json", "assets/orphan.mjs", "assets/s2.js"]);
    const reasons = {};
    for (const b of r.broken_refs) (reasons[b.reason] ||= []).push(b.entry + ":" + b.ref);
    assert.deepEqual(reasons.missing_file, ["hx:assets/gone.js"]);
    assert.deepEqual(reasons.missing_key.sort(), ["h1:missingDep", "s1:goneShared"]);
    assert.deepEqual(reasons.unknown_event, ["h1:ghost.event"]);
    const tuples = r.broken_refs.map((b) => b.entry + "|" + b.ref + "|" + b.reason);
    assert.deepEqual(tuples, [...tuples].sort());
  } finally { fs.rmSync(d, { recursive: true, force: true }); }
});

test("audit: sri mismatch and weak/missing", () => {
  const { d, dp, h1, s1 } = buildDist();
  try {
    fs.writeFileSync(path.join(d, "hook-manifest.json"), JSON.stringify({
      dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri("sha256", dp) },
      eventSchemaFile: "assets/events.json",
      handlers: {
        h1: { file: "assets/h1.js", events: ["order.created"], imports: [], integrity: sri("sha384", Buffer.from("tampered")) },
        h2: { file: "assets/h2.js", events: ["order.created"], imports: [], integrity: "sha384-not-base64!!" },
      },
      shared: {
        s1: { file: "assets/s1.js", isCritical: true, imports: [], integrity: sri("sha256", s1) },
        s2: { file: "assets/s2.js", isCritical: false, imports: [] },
      },
    }));
    const r = auditDist(d);
    const get = (entry, reason) => r.sri_failures.find((f) => f.entry === entry && f.reason === reason);
    assert.ok(get("dispatcherEntry", "weak_or_missing_sri"));
    assert.ok(get("h1", "mismatch"));
    assert.equal(get("h1", "weak_or_missing_sri"), undefined);
    assert.ok(get("h2", "weak_or_missing_sri"));
    assert.ok(get("s1", "weak_or_missing_sri"));
    assert.equal(r.sri_failures.find((f) => f.entry === "s2"), undefined);
  } finally { fs.rmSync(d, { recursive: true, force: true }); }
});

test("audit: import cycles canonicalized and sorted", () => {
  const { d, dp } = buildDist();
  try {
    fs.writeFileSync(path.join(d, "hook-manifest.json"), JSON.stringify({
      dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri("sha384", dp) },
      eventSchemaFile: "assets/events.json",
      handlers: {
        h1: { file: "assets/h1.js", events: ["order.created"], imports: ["s2"], integrity: sri("sha384", Buffer.from("1")) },
      },
      shared: {
        s1: { file: "assets/s1.js", isCritical: false, imports: ["s2"], integrity: sri("sha384", Buffer.from("1")) },
        s2: { file: "assets/s2.js", isCritical: false, imports: ["s1", "h1"], integrity: sri("sha384", Buffer.from("1")) },
      },
    }));
    const r = auditDist(d);
    assert.deepEqual(r.import_cycles, [
      ["h1", "s2", "h1"],
      ["s1", "s2", "s1"],
    ]);
  } finally { fs.rmSync(d, { recursive: true, force: true }); }
});

test("vlq decoder handles negatives and continuation", () => {
  assert.deepEqual(decodeVlq(vlqEncode([0, 1, -1, 16, -16, 1000, -1000])), [0, 1, -1, 16, -16, 1000, -1000]);
});

test("audit: secret tracing through external + inline + index maps", () => {
  const d = tmpd("hk-sm-");
  try {
    const src = [
      "const aws = \"AKIAIOSFODNN7EXAMPLE\";",
      "const gh = \"ghp_" + "a".repeat(36) + "\";",
      "const stripe = \"sk_live_" + "b".repeat(24) + "\";",
      "const pk = \"-----BEGIN PRIVATE KEY-----\";",
      "console.log(aws, gh, stripe, pk);",
    ].join("\n");
    // generated line 2 col 10 (1-based 11) -> source line 0 (aws line) col 12
    const map1 = {
      version: 3,
      sources: ["src/app.js"],
      sourcesContent: [src],
      sourceRoot: "",
      mappings: ";" + vlqEncode([10, 0, 0, 12]),
    };
    fs.writeFileSync(path.join(d, "app.js"), "var x=1;\nconsole.log(x);\n//# sourceMappingURL=app.js.map\n");
    fs.writeFileSync(path.join(d, "app.js.map"), JSON.stringify(map1));

    // inline base64 map on util.mjs: line 1 gen col 3 (1-based 4) -> source line 1 (github line)
    const map2 = { version: 3, sources: ["src/app.js"], sourcesContent: [src], mappings: vlqEncode([3, 0, 1, 5]) };
    const dataUrl = "data:application/json;charset=utf-8;base64," + Buffer.from(JSON.stringify(map2)).toString("base64");
    fs.writeFileSync(path.join(d, "util.mjs"), "abc\n//# sourceMappingURL=" + dataUrl + "\n");

    // index map with sections on idx.js
    const secMapA = { version: 3, sources: ["src/app.js"], sourcesContent: [src], mappings: vlqEncode([7, 0, 2, 0]) };
    const secMapB = { version: 3, sources: ["src/app.js"], sourcesContent: [src], mappings: vlqEncode([2, 0, 3, 0]) };
    const indexMap = {
      version: 3,
      sections: [
        { offset: { line: 0, column: 0 }, map: secMapA },
        { offset: { line: 4, column: 0 }, map: secMapB },
      ],
    };
    fs.writeFileSync(path.join(d, "idx.js"), "//# sourceMappingURL=idx.js.map\n");
    fs.writeFileSync(path.join(d, "idx.js.map"), JSON.stringify(indexMap));

    const r = auditDist(d);
    const kinds = {};
    for (const f of r.secret_findings) (kinds[f.kind] ||= []).push(f);
    assert.ok(kinds.aws_key);
    assert.ok(kinds.github_token);
    assert.ok(kinds.stripe_key);
    assert.ok(kinds.private_key);
    const aws = kinds.aws_key[0];
    assert.equal(aws.gen_file, "app.js");
    assert.equal(aws.gen_line, 2);
    assert.equal(aws.gen_col, 11);
    assert.equal(aws.orig_source, "src/app.js");
    assert.equal(aws.orig_line, 1);
    const gh = kinds.github_token[0];
    assert.equal(gh.gen_file, "util.mjs");
    assert.equal(gh.gen_col, 4);
    assert.equal(gh.orig_line, 2);
    const st = kinds.stripe_key[0];
    assert.equal(st.gen_file, "idx.js");
    assert.equal(st.orig_line, 3);
    assert.equal(kinds.private_key[0].gen_line, 5);
    const keys = r.secret_findings.map((f) => f.gen_file + "|" + f.gen_line + "|" + f.gen_col + "|" + f.kind);
    assert.deepEqual(keys, [...keys].sort());
  } finally { fs.rmSync(d, { recursive: true, force: true }); }
});

test("cli clean and audit end-to-end", () => {
  const d = tmpd("hk-cli-");
  try {
    const fp = path.join(d, "h.json");
    fs.writeFileSync(fp, JSON.stringify({ subscriptions: [{
      id: "billing", targetUrl: "https://hooks.public.test/billing",
      followRedirects: false, timeoutMs: 3000, signingAlg: "HMAC-SHA256",
      signingSecret: "vault:hooks/billing", headers: { "X-App-Id": "billing" },
      previewTemplate: "<p>Invoice paid</p>",
    }] }));
    const cr = runCli(["clean", fp]);
    assert.equal(cr.ok, true);
    assert.equal(cr.blocked_ssrf, 0);
    const assets = path.join(d, "assets");
    fs.mkdirSync(assets);
    const dp = Buffer.from("export const d=1;\n");
    fs.writeFileSync(path.join(assets, "dispatcher.js"), dp);
    fs.writeFileSync(path.join(assets, "events.json"), JSON.stringify({ events: ["order.created"] }));
    fs.writeFileSync(path.join(d, "hook-manifest.json"), JSON.stringify({
      dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri("sha384", dp) },
      eventSchemaFile: "assets/events.json",
      handlers: { h1: { file: "assets/dispatcher.js", events: ["order.created"], imports: [], integrity: sri("sha384", dp) } },
      shared: {},
    }));
    const ar = runCli(["audit", d]);
    assert.equal(ar.ok, true);
    assert.deepEqual(ar.orphan_assets, []);
    assert.deepEqual(ar.broken_refs, []);
    assert.deepEqual(ar.sri_failures, []);
  } finally { fs.rmSync(d, { recursive: true, force: true }); }
});
