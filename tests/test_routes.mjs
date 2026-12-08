import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "postguard.mjs");
const Q = String.fromCharCode(34);
const SQ = String.fromCharCode(39);
function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}
const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function encodeVlq(value) {
  let n = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let d = n & 31;
    n >>>= 5;
    if (n > 0) d |= 32;
    out += B64[d];
  } while (n > 0);
  return out;
}
function encodeMappings(segments) {
  let gl = 0, gc = 0, si = 0, ol = 0, oc = 0;
  const lines = [];
  let cur = [];
  for (const seg of segments) {
    while (gl < seg.genLine) { lines.push(cur.join(",")); cur = []; gl++; gc = 0; }
    const f = [seg.genCol - gc];
    gc = seg.genCol;
    if (seg.srcIdx !== undefined) {
      f.push(seg.srcIdx - si); si = seg.srcIdx;
      f.push(seg.origLine - ol); ol = seg.origLine;
      f.push(seg.origCol - oc); oc = seg.origCol;
    }
    cur.push(f.map(encodeVlq).join(""));
  }
  lines.push(cur.join(","));
  return lines.join(";");
}

test("routeaudit: open redirects and header issues", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-r-"));
  fs.writeFileSync(path.join(dir, "routes-manifest.json"), JSON.stringify({
    redirects: [
      { source: "/a", destination: "/safe" },
      { source: "/b", destination: ":target" },
      { source: "/c", destination: "//evil.example/x" },
      { source: "/d", destination: "https://:host/p" },
      { source: "/e", destination: "javascript:alert(1)" },
    ],
    headers: [{
      source: "/(.*)",
      headers: [
        { key: "Access-Control-Allow-Origin", value: "*" },
        { key: "Access-Control-Allow-Credentials", value: "true" },
        { key: "Content-Security-Policy", value: "default-src " + SQ + "self" + SQ + "; script-src " + SQ + "unsafe-inline" + SQ },
      ],
    }],
  }));
  fs.writeFileSync(path.join(dir, "headers-manifest.json"), JSON.stringify({
    headers: [{
      source: "/api/*",
      headers: [{ key: "Content-Security-Policy", value: "script-src " + SQ + "unsafe-eval" + SQ }],
    }, {
      source: "/*",
      headers: [{ key: "X-Content-Type-Options", value: "nosniff" }],
    }],
  }));
  const d = runCli(["routeaudit", dir]);
  assert.equal(d.open_redirects.length, 4);
  assert.deepEqual(d.open_redirects.map((r) => r.source), ["/b", "/c", "/d", "/e"]);
  assert.ok(d.open_redirects.every((r) => r.reason === "dynamic_host_or_scheme"));
  const issues = d.header_issues.map((h) => h.source + ":" + h.issue).sort();
  assert.ok(issues.includes("/(.*):cors_wildcard_credentials"));
  assert.ok(issues.includes("/(.*):weak_csp"));
  assert.ok(issues.includes("/(.*):missing_nosniff"));
  assert.ok(issues.includes("/api/*:weak_csp"));
  assert.ok(!issues.some((i) => i.startsWith("/*")));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("routeaudit: source map reverse location of secrets", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-m-"));
  const srcLines = [
    "const aws_key = " + Q + "AKIAIOSFODNN7EXAMPLE" + Q + ";",
    "const t = 1;",
    "const gh = " + Q + "ghp_0123456789abcdefghijklmnopqrstuv" + Q + ";",
    "const b = " + Q + "bearer_secret=abcdefgh12345678" + Q + ";",
    "-----BEGIN RSA PRIVATE KEY-----",
    "MIIEpAIBAAKCAQEA0Z3...",
    "-----END RSA PRIVATE KEY-----",
  ];
  const LF = String.fromCharCode(10);
  const src = srcLines.join(LF);
  // Dense mapping: every generated line 0..9 carries a segment.
  const segs = [
    { genLine: 0, genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 },
    { genLine: 1, genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 },
    { genLine: 2, genCol: 8, srcIdx: 0, origLine: 0, origCol: srcLines[0].indexOf("AKIA") },
    { genLine: 3, genCol: 0, srcIdx: 0, origLine: 1, origCol: 0 },
    { genLine: 4, genCol: 0, srcIdx: 0, origLine: 1, origCol: 0 },
    { genLine: 5, genCol: 20, srcIdx: 0, origLine: 2, origCol: srcLines[2].indexOf("ghp_") },
    { genLine: 6, genCol: 0, srcIdx: 0, origLine: 2, origCol: 0 },
    { genLine: 7, genCol: 4, srcIdx: 0, origLine: 3, origCol: srcLines[3].indexOf("bearer_secret") },
    { genLine: 8, genCol: 0, srcIdx: 0, origLine: 3, origCol: 0 },
    { genLine: 9, genCol: 2, srcIdx: 0, origLine: 4, origCol: 0 },
  ];
  const map = { version: 3, file: "bundle.js", sources: ["src/app.js"], sourcesContent: [src], mappings: encodeMappings(segs), names: [] };
  fs.writeFileSync(path.join(dir, "bundle.js.map"), JSON.stringify(map));
  fs.writeFileSync(path.join(dir, "bundle.js"), "var x=1;" + LF + "//# sourceMappingURL=bundle.js.map" + LF);
  const d = runCli(["routeaudit", dir]);
  const kinds = d.secret_findings.map((f) => f.kind).sort();
  assert.ok(kinds.includes("aws_key"));
  assert.ok(kinds.includes("github_token"));
  assert.ok(kinds.includes("bearer_secret"));
  assert.ok(kinds.includes("private_key"));
  const aws = d.secret_findings.find((f) => f.kind === "aws_key");
  assert.equal(aws.gen_line, 3);
  assert.equal(aws.gen_col, 9);
  assert.equal(aws.gen_file, "bundle.js");
  const pk = d.secret_findings.find((f) => f.kind === "private_key");
  assert.equal(pk.gen_line, 10);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("routeaudit: inline base64 map and index sections", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-i-"));
  const LF = String.fromCharCode(10);
  const src = "const aws_key = " + Q + "AKIAIOSFODNN7EXAMPLE" + Q + ";" + LF;
  const segs = [{ genLine: 0, genCol: 0, srcIdx: 0, origLine: 0, origCol: src.indexOf("AKIA") }];
  const map = { version: 3, sources: ["a.js"], sourcesContent: [src], mappings: encodeMappings(segs) };
  const b64 = Buffer.from(JSON.stringify(map)).toString("base64");
  fs.writeFileSync(path.join(dir, "page.mjs"), "var a=1;" + LF + "//# sourceMappingURL=data:application/json;base64," + b64 + LF);
  const idx = { version: 3, file: "split.js", sections: [{ offset: { line: 0, column: 0 }, map }] };
  fs.writeFileSync(path.join(dir, "split.js.map"), JSON.stringify(idx));
  fs.writeFileSync(path.join(dir, "split.js"), "var b=2;" + LF + "//# sourceMappingURL=split.js.map" + LF);
  const d = runCli(["routeaudit", dir]);
  assert.equal(d.secret_findings.filter((f) => f.kind === "aws_key").length, 2);
  fs.rmSync(dir, { recursive: true, force: true });
});
