import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("i18nshield.mjs");
const NODE = process.execPath;

function runCli(args) {
  return JSON.parse(execFileSync(NODE, [BIN, ...args], { encoding: "utf8" }));
}

const B64CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function vlq(value) {
  let v = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = v & 31;
    v >>>= 5;
    if (v > 0) digit |= 32;
    out += B64CHARS[digit];
  } while (v > 0);
  return out;
}

function encodeMappings(rows) {
  return rows.map((segs) => segs.map((s) => {
    const parts = [vlq(s.genCol)];
    if (s.srcIdx !== undefined) {
      parts.push(vlq(s.srcIdx), vlq(s.origLine), vlq(s.origCol));
      if (s.nameIdx !== undefined) parts.push(vlq(s.nameIdx));
    }
    return parts.join("");
  }).join(",")).join(";");
}

function tmpBundle(obj) {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "i18n-c-"));
  const fp = path.join(d, "b.json");
  fs.writeFileSync(fp, JSON.stringify(obj));
  return { d, fp };
}

function clean(obj) {
  const { d, fp } = tmpBundle(obj);
  try { return runCli(["clean", fp]); } finally { fs.rmSync(d, { recursive: true, force: true }); }
}

/* ======================= clean: proto ======================= */

test("clean blocks illegal locales and proto keys", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: { good: "hi", __proto__: "x", "a.constructor.b": "y", "safe.prototype": "z", toString: "t" },
      "EN": { k: "v" },
      "bad locale": { k: "v" },
      "12ab": { k: "v" },
      "zh-CN": { k: "v" },
      constructor: { k: "v" },
    },
  });
  assert.equal(res.blocked_proto, 7);
  assert.deepEqual(Object.keys(res.bundle.locales).sort(), ["en", "zh-CN"]);
  assert.deepEqual(Object.keys(res.bundle.locales.en), ["good"]);
});

test("clean nested proto segments are removed individually", () => {
  const res = clean({
    baseLocale: "en",
    locales: { en: { "a.__proto__.b": 1, "ok.key": 2, prototype: 3 } },
  });
  assert.equal(res.blocked_proto, 2);
  assert.deepEqual(Object.keys(res.bundle.locales.en), ["ok.key"]);
});

test("clean does not pollute Object.prototype", () => {
  const before = Object.keys({}).length;
  clean({ baseLocale: "en", locales: { en: {} }, __proto__: { polluted: 1 } });
  assert.equal({}.polluted, undefined);
  assert.equal(Object.keys({}).length, before);
});

/* ======================= clean: ICU ======================= */

test("clean ICU brace pairing and depth", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        unbalanced: "Hello {name",
        extraClose: "Hello {name}}",
        tooDeep: "{a, plural, other {b, select, x {c, select, y {d, select, z {deep}}}}}",
        okDepth: "{a, plural, other {b, select, x {c, select, y {d}}}}",
      },
    },
  });
  assert.equal(res.blocked_icu, 3);
  assert.ok(res.bundle.locales.en.unbalanced.includes("&#123;"));
  assert.ok(!res.bundle.locales.en.okDepth.includes("&#123;"));
});

test("clean ICU param names and format types", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        badName: "{1name}",
        protoName: "{constructor}",
        badType: "{d, spellout, other}",
        goodType: "{d, date, short}",
        empty: "{}",
      },
    },
  });
  assert.equal(res.blocked_icu, 4);
  assert.equal(res.bundle.locales.en.goodType, "{d, date, short}");
});

test("clean ICU placeholder limit and quote escaping", () => {
  const many = Array.from({ length: 17 }, (_, i) => `{p${i}}`).join(" ");
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        many,
        quoted: "a '{not a brace}' b '' c",
      },
    },
  });
  assert.equal(res.blocked_icu, 1);
  assert.equal(res.bundle.locales.en.quoted, "a '{not a brace}' b '' c");
});

test("clean ICU non-base subset enforcement", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: { k: "Hello {name} {count}" },
      zh: { k: "你好 {name}" },
      fr: { k: "Bonjour {name} {extra}" },
      de: { k: "Hallo {name} {count}" },
    },
  });
  assert.equal(res.blocked_icu, 1);
  assert.ok(res.bundle.locales.fr.k.includes("&#123;"));
  assert.equal(res.bundle.locales.zh.k, "你好 {name}");
});

/* ======================= clean: XSS ======================= */

test("clean XSS comments and PIs", () => {
  const res = clean({
    baseLocale: "en",
    locales: { en: { a: "x<!-- c --!>y", b: "a<?php evil() ?>b", c: "<!-- never closed" } },
  });
  assert.equal(res.blocked_xss, 3);
  assert.equal(res.bundle.locales.en.a, "xy");
  assert.equal(res.bundle.locales.en.b, "ab");
  assert.equal(res.bundle.locales.en.c, "");
});

test("clean XSS dangerous containers including nested svg", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        a: "before<script>alert(1)</script>after",
        b: "<style>.x{}</style>ok",
        c: "<svg><svg onload=alert(1)>leak</svg></svg>tail",
        d: "<iframe src='x'></iframe>z",
        e: "open<script>no close here",
      },
    },
  });
  assert.ok(res.blocked_xss >= 5);
  assert.equal(res.bundle.locales.en.a, "beforeafter");
  assert.equal(res.bundle.locales.en.b, "ok");
  assert.equal(res.bundle.locales.en.c, "tail");
  assert.equal(res.bundle.locales.en.d, "z");
  assert.equal(res.bundle.locales.en.e, "open");
});

test("clean XSS event attributes, encoded URIs and styles", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        a: '<img src=x onerror="alert(1)">safe',
        b: '<a href="&#106;avascript:alert(1)">x</a>',
        c: '<a href="  java&#13;script:alert(1)">x</a>',
        d: '<div style="width: expression(alert(1))">x</div>',
        e: '<div style="background:url(javascript:alert(1))">x</div>',
        f: '<p style="-moz-binding:url(x)">x</p>',
        g: '<a href="https://example.com">ok</a>',
        h: '<b data-x="1">keep</b>',
      },
    },
  });
  assert.equal(res.blocked_xss, 6);
  assert.equal(res.bundle.locales.en.g, '<a href="https://example.com">ok</a>');
  assert.equal(res.bundle.locales.en.h, '<b data-x="1">keep</b>');
  assert.ok(!res.bundle.locales.en.a.includes("onerror"));
});

test("clean XSS protocol-relative and data URI", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: {
        a: '<a href="//evil.test">x</a>',
        b: '<a href="data:text/html,abc">x</a>',
        c: '<form action="vbscript:msgbox(1)"></form>',
      },
    },
  });
  assert.equal(res.blocked_xss, 3);
});

/* ======================= clean: cycles and missing keys ======================= */

test("clean fallback cycles canonical rotation", () => {
  const res = clean({
    baseLocale: "en",
    locales: { en: { a: 1 }, zh: { a: 1 }, fr: { a: 1 }, de: { a: 1 }, ja: { a: 1 } },
    fallbacks: { zh: "fr", fr: "zh", de: "ja", ja: "de", en: "en" },
  });
  assert.deepEqual(res.fallback_cycles, [
    ["de", "ja", "de"],
    ["en", "en"],
    ["fr", "zh", "fr"],
  ]);
});

test("clean missing keys sorted per locale", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: { z: 1, a: 1, m: 1 },
      zh: { a: 1 },
      fr: { z: 1, a: 1, m: 1 },
    },
  });
  assert.deepEqual(res.missing_keys, { zh: ["m", "z"] });
});

test("clean missing keys ignores dropped locales and uses cleaned base", () => {
  const res = clean({
    baseLocale: "en",
    locales: {
      en: { keep: "x", __proto__: "drop" },
      "BAD LOC": { keep: "x" },
      zh: {},
    },
  });
  assert.deepEqual(res.missing_keys, { zh: ["keep"] });
});

/* ======================= audit helpers ======================= */

function sriFor(algo, buf) {
  return `${algo}-` + crypto.createHash(algo).update(buf).digest("base64");
}

function makeDist() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "i18n-a-"));
  fs.mkdirSync(path.join(d, "assets/locales"), { recursive: true });
  return d;
}

function writeJson(fp, obj) {
  fs.writeFileSync(fp, JSON.stringify(obj));
}

function audit(d) {
  try { return runCli(["audit", d]); } finally { fs.rmSync(d, { recursive: true, force: true }); }
}

test("audit orphan assets are recursive and sorted", () => {
  const d = makeDist();
  const rt = Buffer.from("// rt\n");
  fs.writeFileSync(path.join(d, "assets/runtime.js"), rt);
  fs.mkdirSync(path.join(d, "assets/nested"), { recursive: true });
  fs.writeFileSync(path.join(d, "assets/nested/extra.mjs"), "x");
  fs.writeFileSync(path.join(d, "assets/leftover.json"), "{}");
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: { file: "assets/runtime.js", integrity: sriFor("sha384", rt) },
    catalogs: {},
    chunks: {},
  });
  const res = audit(d);
  assert.deepEqual(res.orphan_assets, ["assets/leftover.json", "assets/nested/extra.mjs"]);
});

test("audit broken refs: missing files, missing keys, missing translations", () => {
  const d = makeDist();
  const en = Buffer.from(JSON.stringify({ hello: "Hello" }));
  fs.writeFileSync(path.join(d, "assets/locales/en.json"), en);
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: { file: "assets/gone.js" },
    catalogs: {
      en: { file: "assets/locales/en.json", expectedKeys: ["hello", "bye"], integrity: sriFor("sha384", en) },
      fr: { file: "assets/locales/fr.json" },
    },
    chunks: {
      a: { file: "assets/a.js", imports: ["ghost"] },
    },
  });
  const res = audit(d);
  assert.deepEqual(res.broken_refs, [
    { entry: "a", ref: "assets/a.js", reason: "missing_file" },
    { entry: "a", ref: "ghost", reason: "missing_key" },
    { entry: "catalog:en", ref: "bye", reason: "missing_translation" },
    { entry: "catalog:fr", ref: "assets/locales/fr.json", reason: "missing_file" },
    { entry: "runtimeEntry", ref: "assets/gone.js", reason: "missing_file" },
  ]);
});

test("audit SRI mismatch, weak and missing strong digests", () => {
  const d = makeDist();
  const rt = Buffer.from("rt\n");
  const en = Buffer.from("{}");
  const crit = Buffer.from("crit\n");
  const lazy = Buffer.from("lazy\n");
  fs.writeFileSync(path.join(d, "assets/runtime.js"), rt);
  fs.writeFileSync(path.join(d, "assets/locales/en.json"), en);
  fs.writeFileSync(path.join(d, "assets/crit.js"), crit);
  fs.writeFileSync(path.join(d, "assets/lazy.js"), lazy);
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: { file: "assets/runtime.js", integrity: sriFor("sha256", Buffer.from("tampered")) },
    catalogs: { en: { file: "assets/locales/en.json", integrity: sriFor("sha256", en) } },
    chunks: {
      crit: { file: "assets/crit.js", isCritical: true, integrity: sriFor("sha384", Buffer.from("x")) },
      lazy: { file: "assets/lazy.js", isCritical: false, integrity: sriFor("sha256", lazy) },
    },
  });
  const res = audit(d);
  assert.deepEqual(res.sri_failures, [
    { entry: "catalog:en", file: "assets/locales/en.json", reason: "weak_or_missing_sri" },
    { entry: "crit", file: "assets/crit.js", reason: "mismatch" },
    { entry: "runtimeEntry", file: "assets/runtime.js", reason: "mismatch" },
    { entry: "runtimeEntry", file: "assets/runtime.js", reason: "weak_or_missing_sri" },
  ]);
});

test("audit valid sha384 layout has no findings", () => {
  const d = makeDist();
  const rt = Buffer.from("rt\n");
  const en = Buffer.from(JSON.stringify({ hello: "Hello" }));
  fs.writeFileSync(path.join(d, "assets/runtime.js"), rt);
  fs.writeFileSync(path.join(d, "assets/locales/en.json"), en);
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: { file: "assets/runtime.js", integrity: sriFor("sha384", rt) },
    catalogs: { en: { file: "assets/locales/en.json", expectedKeys: ["hello"], integrity: sriFor("sha512", en) } },
    chunks: {},
  });
  const res = audit(d);
  assert.deepEqual(res.sri_failures, []);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.orphan_assets, []);
});

test("audit import cycles with canonical rotation", () => {
  const d = makeDist();
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: {},
    catalogs: {},
    chunks: {
      a: { imports: ["b"] },
      b: { imports: ["c"] },
      c: { imports: ["a"] },
      x: { imports: ["x"] },
      m: { imports: ["n"] },
      n: { imports: ["m"] },
    },
  });
  const res = audit(d);
  assert.deepEqual(res.import_cycles, [
    ["a", "b", "c", "a"],
    ["m", "n", "m"],
    ["x", "x"],
  ]);
});

/* ======================= audit: sourcemap secrets ======================= */

const AWS = "AKIAIOSFODNN7EXAMPLE";
const GH = "ghp_0123456789abcdefghijklmnopqrstuvwxyz09";
const SK = "sk_test_0123456789abcdefABCDEFGHIJ";
const PEM = "-----BEGIN PRIVATE KEY-----";

test("audit secret findings via external v3 source map with negative VLQ", () => {
  const d = makeDist();
  const srcDir = path.join(d, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  const sourceLines = [
    "export const a = 1;",
    `const key = "${AWS}";`,
    "export const b = 2;",
    `const token = "${GH}";`,
    "export const c = 3;",
  ];
  const sourceText = sourceLines.join("\n") + "\n";
  fs.writeFileSync(path.join(srcDir, "mod.js"), sourceText);
  const genLines = [
    "var a=1;",
    "var key=1;",
    "var b=2;",
    "var token=2;",
    "var c=3;",
  ];
  const genText = genLines.join("\n") + "\n";
  const rows = [
    [{ genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 }],
    [{ genCol: 0, srcIdx: 0, origLine: 1, origCol: 0 }],
    [{ genCol: 0, srcIdx: 0, origLine: 1, origCol: 0 }],
    [{ genCol: 4, srcIdx: 0, origLine: 1, origCol: 0 }],
    [{ genCol: -4, srcIdx: 0, origLine: 1, origCol: 0 }],
  ];
  const map = {
    version: 3,
    file: "mod.bundle.js",
    sources: ["../src/mod.js"],
    names: [],
    mappings: encodeMappings(rows),
  };
  fs.writeFileSync(path.join(d, "assets/mod.bundle.js"), genText + "//# sourceMappingURL=mod.bundle.js.map\n");
  fs.writeFileSync(path.join(d, "assets/mod.bundle.js.map"), JSON.stringify(map));
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: {},
    catalogs: {},
    chunks: {},
  });
  const res = audit(d);
  assert.equal(res.secret_findings.length, 2);
  assert.deepEqual(res.secret_findings, [
    {
      gen_file: "assets/mod.bundle.js",
      gen_line: 2,
      gen_col: 0,
      kind: "aws_key",
      orig_source: "src/mod.js",
      orig_line: 2,
    },
    {
      gen_file: "assets/mod.bundle.js",
      gen_line: 4,
      gen_col: 4,
      kind: "github_token",
      orig_source: "src/mod.js",
      orig_line: 4,
    },
  ]);
});

test("audit secret findings via inline base64 map with sourcesContent", () => {
  const d = makeDist();
  const sourceText = `const stripe = "${SK}";\n${PEM}\n`;
  const genText = "var stripe=1;\nvar pem=2;\n";
  const rows = [
    [{ genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 }],
    [{ genCol: 0, srcIdx: 0, origLine: 1, origCol: 0 }],
  ];
  const map = {
    version: 3,
    sources: ["inline.js"],
    sourcesContent: [sourceText],
    mappings: encodeMappings(rows),
  };
  const dataUrl = "data:application/json;charset=utf-8;base64," + Buffer.from(JSON.stringify(map)).toString("base64");
  fs.writeFileSync(path.join(d, "assets/inline.js"), genText + "//# sourceMappingURL=" + dataUrl + "\n");
  writeJson(path.join(d, "i18n-manifest.json"), { runtimeEntry: {}, catalogs: {}, chunks: {} });
  const res = audit(d);
  assert.deepEqual(res.secret_findings.map((f) => f.kind), ["stripe_key", "private_key"]);
  assert.equal(res.secret_findings[0].gen_line, 1);
  assert.equal(res.secret_findings[1].gen_line, 2);
});

test("audit index map sections and query/hash map URLs", () => {
  const d = makeDist();
  const srcA = `const a="${AWS}";\n`;
  const srcB = `const b="${GH}";\n`;
  fs.mkdirSync(path.join(d, "src"), { recursive: true });
  fs.writeFileSync(path.join(d, "src/a.js"), srcA);
  fs.writeFileSync(path.join(d, "src/b.js"), srcB);
  const mapA = {
    version: 3,
    sources: ["../src/a.js"],
    mappings: encodeMappings([[{ genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 }]]),
  };
  const mapB = {
    version: 3,
    sources: ["../src/b.js"],
    mappings: encodeMappings([[{ genCol: 3, srcIdx: 0, origLine: 0, origCol: 0 }]]),
  };
  const indexMap = {
    version: 3,
    sections: [
      { offset: { line: 0, column: 0 }, map: mapA },
      { offset: { line: 1, column: 0 }, map: mapB },
    ],
  };
  fs.writeFileSync(path.join(d, "assets/app.js"), "var a=1;\nvar b=2;\n//# sourceMappingURL=app.js.map?v=2#frag\n");
  fs.writeFileSync(path.join(d, "assets/app.js.map"), JSON.stringify(indexMap));
  writeJson(path.join(d, "i18n-manifest.json"), { runtimeEntry: {}, catalogs: {}, chunks: {} });
  const res = audit(d);
  assert.deepEqual(res.secret_findings, [
    { gen_file: "assets/app.js", gen_line: 1, gen_col: 0, kind: "aws_key", orig_source: "src/a.js", orig_line: 1 },
    { gen_file: "assets/app.js", gen_line: 2, gen_col: 3, kind: "github_token", orig_source: "src/b.js", orig_line: 1 },
  ]);
});

test("audit sourceRoot joins and smallest gen col chosen", () => {
  const d = makeDist();
  const sourceText = `const k="${SK}";\n`;
  const rows = [
    [
      { genCol: 9, srcIdx: 0, origLine: 0, origCol: 0 },
      { genCol: -7, srcIdx: 0, origLine: 0, origCol: 6 },
      { genCol: 3, srcIdx: 0, origLine: 0, origCol: 4 },
    ],
  ];
  const map = {
    version: 3,
    sourceRoot: "rootsrc",
    sources: ["deep/mod.js"],
    sourcesContent: [sourceText],
    mappings: encodeMappings(rows),
  };
  fs.writeFileSync(path.join(d, "assets/r.js"), "var k=1;\n//# sourceMappingURL=r.js.map\n");
  fs.writeFileSync(path.join(d, "assets/r.js.map"), JSON.stringify(map));
  writeJson(path.join(d, "i18n-manifest.json"), { runtimeEntry: {}, catalogs: {}, chunks: {} });
  const res = audit(d);
  assert.equal(res.secret_findings.length, 1);
  assert.equal(res.secret_findings[0].gen_col, 2);
  assert.equal(res.secret_findings[0].kind, "stripe_key");
});

test("audit non-critical chunk tolerates weak sha256, critical does not", () => {
  const d = makeDist();
  const crit = Buffer.from("crit\n");
  const lazy = Buffer.from("lazy\n");
  fs.writeFileSync(path.join(d, "assets/crit.js"), crit);
  fs.writeFileSync(path.join(d, "assets/lazy.js"), lazy);
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: {},
    catalogs: {},
    chunks: {
      crit: { file: "assets/crit.js", isCritical: true, integrity: sriFor("sha256", crit) },
      lazy: { file: "assets/lazy.js", isCritical: false, integrity: sriFor("sha256", lazy) },
    },
  });
  const res = audit(d);
  assert.deepEqual(res.sri_failures, [
    { entry: "crit", file: "assets/crit.js", reason: "weak_or_missing_sri" },
  ]);
});

test("audit last sourceMappingURL wins and inline non-base64 works", () => {
  const d = makeDist();
  const sourceText = `const a="${AWS}";\n`;
  const map = {
    version: 3,
    sources: ["s.js"],
    sourcesContent: [sourceText],
    mappings: encodeMappings([[{ genCol: 0, srcIdx: 0, origLine: 0, origCol: 0 }]]),
  };
  const dataUrl = "data:application/json," + encodeURIComponent(JSON.stringify(map));
  const body = [
    "//# sourceMappingURL=stale.map",
    "var a=1;",
    "//# sourceMappingURL=" + dataUrl,
    "",
  ].join("\n");
  fs.writeFileSync(path.join(d, "assets/m.js"), body);
  writeJson(path.join(d, "i18n-manifest.json"), { runtimeEntry: {}, catalogs: {}, chunks: {} });
  const res = audit(d);
  assert.equal(res.secret_findings.length, 1);
  assert.equal(res.secret_findings[0].kind, "aws_key");
  assert.equal(res.secret_findings[0].gen_line, 1);
});

test("audit larger import graph finds all distinct simple cycles once", () => {
  const d = makeDist();
  writeJson(path.join(d, "i18n-manifest.json"), {
    runtimeEntry: {},
    catalogs: {},
    chunks: {
      a: { imports: ["b", "d"] },
      b: { imports: ["c"] },
      c: { imports: ["a"] },
      d: { imports: ["a"] },
      leaf: { imports: [] },
    },
  });
  const res = audit(d);
  assert.deepEqual(res.import_cycles, [
    ["a", "b", "c", "a"],
    ["a", "d", "a"],
  ]);
});

test("clean handles missing/empty bundle fields gracefully", () => {
  const res = clean({});
  assert.equal(res.ok, true);
  assert.equal(res.blocked_proto, 0);
  assert.deepEqual(res.bundle.locales, {});
  assert.deepEqual(res.fallback_cycles, []);
  assert.deepEqual(res.missing_keys, {});
});

test("clean non-string messages are preserved and never scanned", () => {
  const res = clean({
    baseLocale: "en",
    locales: { en: { n: 42, b: true, s: "plain {x}" } },
  });
  assert.equal(res.blocked_icu, 0);
  assert.equal(res.bundle.locales.en.n, 42);
  assert.equal(res.bundle.locales.en.b, true);
  assert.equal(res.bundle.locales.en.s, "plain {x}");
});
