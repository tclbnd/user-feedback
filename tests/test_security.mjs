import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { cleanSpec, auditDist } from "../oapishield.mjs";

const BIN = path.resolve(import.meta.dirname, "..", "oapishield.mjs");
const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function mkDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "oapi-sec-"));
}
function write(p, s) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  fs.writeFileSync(p, s);
}
function rm(dir) {
  fs.rmSync(dir, { recursive: true, force: true });
}
function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}
function sha384(body) {
  return "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
}
function vlq(v) {
  let n = v < 0 ? ((-v) << 1) | 1 : v << 1;
  let out = "";
  do {
    let d = n & 31;
    n = n >>> 5;
    if (n > 0) d |= 32;
    out += B64[d];
  } while (n > 0);
  return out;
}
function mappingsFromLines(lines) {
  let si = 0, ol = 0, oc = 0;
  return lines
    .map((segs) => {
      let gc = 0;
      return segs
        .map((s) => {
          const dgc = s.gc - gc;
          gc = s.gc;
          const parts = [vlq(dgc)];
          if (s.si !== undefined) {
            parts.push(vlq(s.si - si), vlq(s.ol - ol), vlq(s.oc - oc));
            si = s.si;
            ol = s.ol;
            oc = s.oc;
          }
          return parts.join("");
        })
        .join(",");
    })
    .join(";");
}

test("clean blocks external/local $ref SSRF and keeps local pointers", () => {
  const refs = [
    "https://evil.example.com/spec.json#/Foo",
    "http://127.0.0.1:8080/x.json",
    "file:///etc/passwd",
    "ftp://ftp.example.com/a.json",
    "gopher://evil:70/_x",
    "data:application/json,{}",
    "//evil.example.com/x.json",
    "./external.json",
    "../secret.json",
    "external.json",
  ];
  const spec = {
    openapi: "3.0.3",
    info: { title: "t", version: "1" },
    components: {
      schemas: {
        A: { type: "object" },
        Bad: { type: "object", properties: Object.fromEntries(refs.map((r, i) => [`p${i}`, { $ref: r }])) },
      },
    },
    paths: {
      good: { $ref: "#/components/schemas/A" },
      escaped: { $ref: "#/components/schemas/User~1Name" },
      traversal: { $ref: "#/components/schemas/../schemas/A" },
    },
  };
  const d = cleanSpec(spec);
  assert.equal(d.blocked_ssrf, refs.length + 1);
  const blob = JSON.stringify(d.spec);
  for (const r of refs) assert.ok(!blob.includes(r), `removed ${r}`);
  assert.equal(d.spec.paths.good.$ref, "#/components/schemas/A");
  assert.equal(d.spec.paths.escaped.$ref, "#/components/schemas/User~1Name");
  assert.equal(d.spec.paths.traversal.$ref, undefined);
});

test("clean filters dangerous servers", () => {
  const bad = [
    "http://api.test/v1", "https://localhost:8080", "https://api.local", "https://svc.internal/x",
    "https://0.0.0.0/", "https://127.0.0.1/", "https://10.1.2.3/", "https://169.254.169.254/",
    "https://192.168.1.1/", "https://172.16.0.1/", "https://172.31.0.1/", "https://[::1]/",
    "https://[fc00::1]/", "https://[fd12::34]/", "https://[fe80::1]/", "https://user:pass@api.test/",
    "https://api.test@127.0.0.1/", "ftp://api.test/",
  ];
  const good = ["https://api.ok.test/v1", "https://172.32.0.1/", "https://[2001:db8::1]/", "  https://trimmed.ok.test  "];
  const d = cleanSpec({ openapi: "3.0.3", info: { title: "t", version: "1" }, servers: [...bad, ...good].map((url) => ({ url })) });
  assert.equal(d.blocked_ssrf, bad.length);
  assert.equal(d.spec.servers.length, good.length);
  assert.ok(d.spec.servers.some((s) => s.url === "https://trimmed.ok.test"));
  assert.ok(!d.spec.servers.some((s) => s.url.includes("127.0.0.1")));
});

test("clean reports missing refs and canonical simple cycles", () => {
  const spec = {
    openapi: "3.0.3", info: { title: "t", version: "1" },
    paths: {
      "/a": { get: { responses: { 200: { description: "x", content: { "application/json": { schema: { $ref: "#/components/schemas/Ghost" } } } } } } },
    },
    components: {
      schemas: {
        Node: { properties: { t: { $ref: "#/components/schemas/Tree" } } },
        Tree: { properties: { n: { $ref: "#/components/schemas/Node" } } },
        A: { properties: { b: { $ref: "#/components/schemas/B" } } },
        B: { properties: { c: { $ref: "#/components/schemas/C" } } },
        C: { properties: { a: { $ref: "#/components/schemas/A" } } },
        Self: { properties: { s: { $ref: "#/components/schemas/Self" } } },
        Dangler: { properties: { x: { $ref: "#/components/schemas/NoSuch" } } },
      },
    },
  };
  const d = cleanSpec(spec);
  assert.deepEqual(d.missing_refs, ["Ghost", "NoSuch"]);
  assert.equal(d.blocked_cycles, d.ref_cycles.length);
  assert.ok(d.ref_cycles.some((c) => JSON.stringify(c) === JSON.stringify(["A", "B", "C", "A"])));
  assert.ok(d.ref_cycles.some((c) => JSON.stringify(c) === JSON.stringify(["Node", "Tree", "Node"])));
  assert.ok(d.ref_cycles.some((c) => JSON.stringify(c) === JSON.stringify(["Self", "Self"])));
  const firsts = d.ref_cycles.map((c) => c[0]);
  assert.deepEqual(firsts, [...firsts].sort());
});

test("clean neutralizes XSS in descriptions and summaries", () => {
  const cases = [
    ["<script>alert(1)</script>", ""],
    ["<!-- c --!>", ""],
    ["<?php x(); ?>", ""],
    ["<iframe src='https://evil/'></iframe>", ""],
    ["<img src=x onerror=alert(1)>", ""],
    ["<div onclick=\"alert(1)\">hi</div>", "hi"],
    ["[x](javascript:alert(1))", "x"],
    ["[x](java&#115;cript:alert(1))", "x"],
    ["[x](java\tscript:alert(1))", "x"],
    ["![alt](data:text/html,x)", "alt"],
    ["[x](//evil.com/x)", "x"],
    ["<javascript:alert(1)>", "javascript:alert(1)"],
    ["[ok](https://ok.test/a)", "[ok](https://ok.test/a)"],
    ["[m](mailto:a@b.com)", "[m](mailto:a@b.com)"],
    ["[r](/docs/a)", "[r](/docs/a)"],
    ["<b>bold</b>", "<b>bold</b>"],
  ];
  for (const [input, expected] of cases) {
    const d = cleanSpec({ openapi: "3.0.3", info: { title: "t", version: "1", description: input }, paths: {} });
    assert.equal(d.spec.info.description, expected, `input ${JSON.stringify(input)}`);
    assert.ok(d.blocked_xss >= 1 || expected === input || expected === "<b>bold</b>", `count for ${input}`);
  }
  const nested = cleanSpec({
    openapi: "3.0.3", info: { title: "t", version: "1" },
    paths: { "/x": { get: { summary: "<script>s()</script>", description: "d <img src=x onerror=y>", responses: {} } } },
  });
  const blob = JSON.stringify(nested.spec);
  assert.ok(!blob.includes("<script>"));
  assert.ok(!blob.includes("onerror"));
  const urls = cleanSpec({
    openapi: "3.0.3", info: { title: "t", version: "1", contact: { url: "http://evil/" } },
    externalDocs: { url: "javascript:alert(1)" }, paths: {},
  });
  assert.equal(urls.spec.info.contact.url, undefined);
  assert.equal(urls.spec.externalDocs.url, undefined);
  assert.ok(urls.blocked_xss >= 2);
});

test("audit finds recursive orphans, broken refs and operation mismatches", () => {
  const dir = mkDir();
  try {
    write(path.join(dir, "assets/openapi.json"), JSON.stringify({ paths: { "/a": { get: { operationId: "opA" } } } }));
    write(path.join(dir, "assets/c1.js"), "c1");
    write(path.join(dir, "assets/chunks/k1.js"), "k1");
    write(path.join(dir, "assets/vendor/leftover.js"), "x");
    write(path.join(dir, "assets/sub/deep.json"), "{}");
    write(path.join(dir, "assets/stray.d.ts"), "x");
    write(path.join(dir, "assets/x.map"), "{}");
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({
      sdkEntry: { file: "assets/missing-entry.js" },
      specFile: "assets/openapi.json",
      clients: { c1: { file: "assets/c1.js", types: "assets/missing.d.ts", operations: ["opA", "opGhost"], imports: ["ghostKey"] } },
      chunks: { k1: { file: "assets/chunks/k1.js", imports: ["missingDep"] } },
    }));
    const d = auditDist(dir);
    assert.deepEqual(d.orphan_assets, ["assets/stray.d.ts", "assets/sub/deep.json", "assets/vendor/leftover.js"]);
    assert.ok(!d.orphan_assets.includes("assets/x.map"));
    const keys = d.broken_refs.map((r) => `${r.entry}|${r.ref}|${r.reason}`);
    for (const e of [
      "sdkEntry|assets/missing-entry.js|missing_file",
      "c1|assets/missing.d.ts|missing_file",
      "c1|ghostKey|missing_key",
      "k1|missingDep|missing_key",
      "c1|opGhost|missing_operation",
    ]) assert.ok(keys.includes(e), e);
    assert.ok(!keys.includes("c1|opA|missing_operation"));
  } finally {
    rm(dir);
  }
});

test("audit verifies SRI mismatch and strong-digest requirements", () => {
  const dir = mkDir();
  try {
    const good = "export const g=1;\n";
    write(path.join(dir, "assets/sdk.js"), good);
    write(path.join(dir, "assets/c1.js"), good);
    write(path.join(dir, "assets/c2.js"), good);
    write(path.join(dir, "assets/kCrit.js"), good);
    write(path.join(dir, "assets/kBad.js"), "tampered\n");
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({
      sdkEntry: { file: "assets/sdk.js", integrity: sha384(good) },
      clients: {
        c1: { file: "assets/c1.js", integrity: "sha256-" + crypto.createHash("sha256").update(good).digest("base64") },
        c2: { file: "assets/c2.js" },
      },
      chunks: {
        kCrit: { file: "assets/kCrit.js", isCritical: true, integrity: "sha512-" + crypto.createHash("sha512").update(good).digest("base64") },
        kBad: { file: "assets/kBad.js", isCritical: false, integrity: sha384(good) },
      },
    }));
    const d = auditDist(dir);
    const keys = d.sri_failures.map((r) => `${r.entry}|${r.reason}`);
    assert.ok(keys.includes("c1|weak_or_missing_sri"));
    assert.ok(keys.includes("c2|weak_or_missing_sri"));
    assert.ok(keys.includes("kBad|mismatch"));
    assert.ok(!keys.includes("sdkEntry|weak_or_missing_sri"));
    assert.ok(!keys.includes("kCrit|weak_or_missing_sri"));
  } finally {
    rm(dir);
  }
});

test("audit enumerates merged client/chunk import cycles", () => {
  const dir = mkDir();
  try {
    for (const f of ["ca", "cb", "ck1", "ck2"]) write(path.join(dir, `assets/${f}.js`), `// ${f}\n`);
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({
      sdkEntry: {},
      clients: { ca: { file: "assets/ca.js", imports: ["cb"] }, cb: { file: "assets/cb.js", imports: ["ca"] } },
      chunks: { ck1: { file: "assets/ck1.js", imports: ["ck2"] }, ck2: { file: "assets/ck2.js", imports: ["ck1"] } },
    }));
    const d = auditDist(dir);
    assert.ok(d.import_cycles.some((c) => JSON.stringify(c) === JSON.stringify(["ca", "cb", "ca"])));
    assert.ok(d.import_cycles.some((c) => JSON.stringify(c) === JSON.stringify(["ck1", "ck2", "ck1"])));
  } finally {
    rm(dir);
  }
});

test("audit traces AWS secret through external map with query/hash and sourceRoot", () => {
  const dir = mkDir();
  try {
    const secret = "AKIAIOSFODNN7EXAMPLE";
    const bundle = `const h=1;\nconst aws="${secret}";\nconst t=2;\n//# sourceMappingURL=bundle.js.map?v=3#h\n`;
    const idx = bundle.indexOf(secret);
    const before = bundle.slice(0, idx);
    const gl0 = before.split("\n").length - 1;
    const gc0 = idx - (before.lastIndexOf("\n") + 1);
    write(path.join(dir, "assets/bundle.js"), bundle);
    write(path.join(dir, "assets/bundle.js.map"), JSON.stringify({
      version: 3, sources: ["config.js"], sourceRoot: "../src",
      mappings: mappingsFromLines([[], [{ gc: gc0, si: 0, ol: 6, oc: 10 }], []]),
    }));
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({ sdkEntry: { file: "assets/bundle.js" }, clients: {}, chunks: {} }));
    let d = auditDist(dir);
    let f = d.secret_findings.find((x) => x.kind === "aws_key");
    assert.ok(f, JSON.stringify(d.secret_findings));
    assert.equal(f.gen_file, "assets/bundle.js");
    assert.equal(f.gen_line, gl0 + 1);
    assert.equal(f.gen_col, gc0 + 1);
    assert.equal(f.orig_source, "../src/config.js");
    assert.equal(f.orig_line, 7);

  } finally {
    rm(dir);
  }
});

test("audit traces GitHub token through inline data-URI map with negative VLQ", () => {
  const dir = mkDir();
  try {
    const gh = "ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789";
    const b2 = `// first//# sourceMappingURL=old.js.map\nconst t="${gh}";\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,__MAP__\n`;
    const gi = b2.indexOf(gh);
    const gb = b2.slice(0, gi);
    const ggl = gb.split("\n").length - 1;
    const ggc = gi - (gb.lastIndexOf("\n") + 1);
    const map2 = JSON.stringify({ version: 3, sources: ["token.ts"], mappings: mappingsFromLines([[{ gc: 0, si: 0, ol: 2, oc: 0 }], [{ gc: ggc, si: 0, ol: 1, oc: 4 }]]) });
    write(path.join(dir, "assets/inline.js"), b2.replace("__MAP__", Buffer.from(map2).toString("base64")));
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({ sdkEntry: { file: "assets/inline.js" }, clients: {}, chunks: {} }));
    const d = auditDist(dir);
    const f = d.secret_findings.find((x) => x.kind === "github_token");
    assert.ok(f, JSON.stringify(d.secret_findings));
    assert.equal(f.gen_line, ggl + 1);
    assert.equal(f.gen_col, ggc + 1);
    assert.equal(f.orig_source, "token.ts");
    assert.equal(f.orig_line, 2);
  } finally {
    rm(dir);
  }
});

test("audit traces Stripe key through indexed section map with offset", () => {
  const dir = mkDir();
  try {
    const sk = "sk_live_0123456789abcdefABCDEF0123";
    const b3 = `line one\nline two\nconst k="${sk}";\n//# sourceMappingURL=idx.js.map\n`;
    const si3 = b3.indexOf(sk);
    const b3b = b3.slice(0, si3);
    const agl = b3b.split("\n").length - 1;
    const agc = si3 - (b3b.lastIndexOf("\n") + 1);
    write(path.join(dir, "assets/idx.js"), b3);
    write(path.join(dir, "assets/idx.js.map"), JSON.stringify({
      version: 3,
      sections: [{ offset: { line: agl, column: 3 }, map: { version: 3, sources: ["pay.ts"], mappings: mappingsFromLines([[{ gc: agc - 3, si: 0, ol: 9, oc: 0 }]]) } }],
    }));
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({ sdkEntry: { file: "assets/idx.js" }, clients: {}, chunks: {} }));
    const d = auditDist(dir);
    const f = d.secret_findings.find((x) => x.kind === "stripe_key");
    assert.ok(f, JSON.stringify(d.secret_findings));
    assert.equal(f.gen_line, agl + 1);
    assert.equal(f.gen_col, agc + 1);
    assert.equal(f.orig_source, "pay.ts");
    assert.equal(f.orig_line, 10);
  } finally {
    rm(dir);
  }
});

test("audit reverse-traces sourcesContent secrets and applies min-gen-col tie-break", () => {
  const dir = mkDir();
  try {
    const pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAx\nabcdef\n-----END RSA PRIVATE KEY-----";
    const bundle = "const x = 1;\n//# sourceMappingURL=rev.js.map\n";
    const sourceContent = `// source line 1\n${pem}\n`;
    const pemLine = sourceContent.split("\n").findIndex((l) => l.includes("BEGIN RSA")) + 1;
    write(path.join(dir, "assets/rev.js"), bundle);
    write(path.join(dir, "assets/rev.js.map"), JSON.stringify({
      version: 3, sources: ["keys.pem.js"], sourcesContent: [sourceContent],
      mappings: mappingsFromLines([[], [{ gc: 20, si: 0, ol: pemLine - 1, oc: 0 }, { gc: 5, si: 0, ol: pemLine - 1, oc: 0 }]]),
    }));
    write(path.join(dir, "sdk-manifest.json"), JSON.stringify({ sdkEntry: { file: "assets/rev.js" }, clients: {}, chunks: {} }));
    const d = auditDist(dir);
    const f = d.secret_findings.find((x) => x.kind === "private_key");
    assert.ok(f, JSON.stringify(d.secret_findings));
    assert.equal(f.gen_line, 2);
    assert.equal(f.gen_col, 6);
    assert.equal(f.orig_source, "keys.pem.js");
    assert.equal(f.orig_line, pemLine);
  } finally {
    rm(dir);
  }
});

test("CLI clean and audit commands work end to end", () => {
  const dir = mkDir();
  try {
    const specPath = path.join(dir, "spec.json");
    write(specPath, JSON.stringify({
      openapi: "3.0.3", info: { title: "c", version: "1", description: "<script>bad()</script>" },
      servers: [{ url: "http://127.0.0.1/" }], paths: {}, components: { schemas: {} },
    }));
    const out = runCli(["clean", specPath]);
    assert.equal(out.ok, true);
    assert.equal(out.blocked_ssrf, 1);
    assert.ok(out.blocked_xss >= 1);

    const dist = mkDir();
    try {
      write(path.join(dist, "assets/sdk.js"), "x");
      write(path.join(dist, "sdk-manifest.json"), JSON.stringify({ sdkEntry: { file: "assets/sdk.js" }, clients: {}, chunks: {} }));
      const aud = runCli(["audit", dist]);
      assert.equal(aud.ok, true);
      assert.deepEqual(aud.orphan_assets, []);
      assert.deepEqual(aud.broken_refs, []);
    } finally {
      rm(dist);
    }
  } finally {
    rm(dir);
  }
});
