import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import {
  sanitizeCss,
  auditSite,
  evaluateCspHeaders,
  decodeVlq,
  encodeMappings,
} from "../cspshield.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, "..");
const nodeBin = process.execPath;
const nodeEnv = { ...process.env, ELECTRON_RUN_AS_NODE: "1" };

function tmpDir(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

/* ------------------------------ CSS cases ------------------------------ */

const CSS_BLOCK_CASES = [
  ["plain expression", ".a { width: expression(alert(1)); color: blue; }", ["expression", "alert"]],
  ["upper expression", ".a { WIDTH: EXPRESSION(alert(1)); }", ["expression"]],
  ["hex escaped keyword (space terminator)", ".a { width: e\\78 pression(alert(1)); }", ["expression"]],
  ["hex escaped keyword (no terminator)", ".a { width: \\65 xpression(alert(1)); }", ["expression"]],
  ["fully hex keyword", ".a { width: \\65\\78\\70\\72\\65\\73\\73\\69\\6f\\6e(1); }", ["expression"]],
  ["comment split expression", ".a { width: exp/**/ression(alert(1)); }", ["expression"]],
  ["comment split behavior property", ".a { behavior/**/: url(x.htc); color: red; }", ["behavior", "htc"]],
  ["behavior decl", ".a { behavior: url(x.htc); color: green; }", ["behavior", "htc"]],
  ["moz binding", ".a { -moz-binding: url(evil.xml); }", ["binding", "evil"]],
  ["plain import", "@import url(https://evil.test/a.css); .a { color: red; }", ["@import", "evil.test"]],
  ["comment split import", "@i/**/mport url(https://evil.test/a.css); .a { color: red; }", ["@import", "evil.test"]],
  ["escaped import", "@\\69 mport url(https://evil.test/a.css);", ["@import", "evil.test"]],
  ["charset at-rule", "@charset \"UTF-7\"; .a { color: red; }", ["@charset"]],
  ["namespace at-rule", "@namespace url(http://www.w3.org/1999/xhtml);", ["@namespace"]],
  ["font-face external", "@font-face { font-family: Evil; src: url(https://evil.test/f.woff2); }", ["@font-face", "evil.test", "woff"]],
  ["font-face escaped name", "@f\\6f nt-face { src: url(/static/f.woff); }", ["@font-face"]],
  ["image-set", ".a { background-image: image-set(url(\"/static/x.png\") 1x); }", ["image-set"]],
  ["image-set external", ".a { background-image: image-set(url(https://evil.test/x.png) 2x); }", ["image-set", "evil.test"]],
  ["traversal dotdot", ".a { background-image: url(\"/static/../etc/passwd\"); }", ["..", "passwd"]],
  ["traversal dotdot segment", ".a { background-image: url(/static/a/../../b); }", [".."]],
  ["traversal encoded dots", ".a { background-image: url(\"/static/%2e%2e/%2e%2e/etc\"); }", ["%2e", "etc"]],
  ["traversal escaped slash dots", ".a { background-image: url(\"\\2f static\\2f ..\\2f secret.png\"); }", ["..", "secret"]],
  ["absolute external url", ".a { background-image: url(https://evil.test/bg.png); }", ["evil.test", "https"]],
  ["protocol-relative url", ".a { background-image: url(//evil.test/bg.png); }", ["evil.test"]],
  ["data url", ".a { background-image: url(\"data:text/html,<script>alert(1)</script>\"); }", ["data:"]],
  ["sensitive value attr", ".a[value^=\"a\"] { color: red; }", ["value"]],
  ["sensitive password attr", "input[password] { color: red; }", ["password"]],
  ["sensitive token attr", "[token^=\"abc\"] { background: red; }", ["token"]],
  ["sensitive secret attr", "[secret$=\"x\"] { color: red; }", ["secret"]],
  ["sensitive nonce attr", "[nonce] { color: red; }", ["nonce"]],
  ["sensitive csrf attr", "[csrf-token] { color: red; }", ["csrf"]],
  ["sensitive upper", "[TOKEN=\"x\"] { color: red; }", ["token"]],
  ["sensitive comment split", "[tok/**/en] { color: red; }", ["token"]],
  ["sensitive escape split", "[t\\6f ken] { color: red; }", ["token"]],
  ["style closure raw", ".a { color: red; } </style><script>alert(1)</script>", ["</style", "<script", "alert"]],
  ["style closure escaped", ".a { color: red; } \\3c/style\\3e", ["</style"]],
  ["style closure encoded full", "\\3cstyle\\3ebody{color:red}\\3c/style\\3e", ["style"]],
  ["html comment close", ".a { color: red; } <!-- -->", ["<!--", "-->"]],
  ["position fixed", ".a { position: fixed; color: red; }", ["fixed"]],
  ["url on padding", ".a { color: red; padding: url(\"/static/x.png\"); }", ["url("]],
  ["javascript value", ".a { color: javascript:alert(1); }", ["javascript"]],
];

for (const [name, input, markers] of CSS_BLOCK_CASES) {
  test(`css blocks: ${name}`, () => {
    const r = sanitizeCss(input);
    assert.equal(r.ok, true);
    const lower = r.css.toLowerCase();
    for (const mk of markers) {
      assert.ok(!lower.includes(mk.toLowerCase()), `marker "${mk}" leaked in output: ${JSON.stringify(r.css)}`);
    }
    assert.ok(!/[<>]/.test(r.css), `angle bracket in output: ${JSON.stringify(r.css)}`);
    assert.ok(!r.css.includes("<!--") && !r.css.includes("-->"), "html comment sequence in output");
    assert.ok(!/[\\]/.test(r.css), `backslash in output: ${JSON.stringify(r.css)}`);
    // strict two-pass idempotency
    const r2 = sanitizeCss(r.css);
    assert.equal(r2.css, r.css, `idempotency mismatch for ${name}\nfirst=${JSON.stringify(r.css)}\nsecond=${JSON.stringify(r2.css)}`);
    assert.equal(sanitizeCss(r2.css).css, r2.css);
  });
}

test("css keeps safe rules and canonical static url", () => {
  const r = sanitizeCss(
    `.btn { color: #222; padding: 8px; background-image: url("/static/bg.png"); font-size: 14px; display: flex; gap: 4px; }`,
  );
  assert.match(r.css, /color: #222/);
  assert.match(r.css, /padding: 8px/);
  assert.match(r.css, /url\("\/static\/bg\.png"\)/);
  assert.equal(r.css.includes("<"), false);
  const r2 = sanitizeCss(r.css);
  assert.equal(r2.css, r.css);
});

test("css keeps benign attribute selectors", () => {
  const r = sanitizeCss(`[data-theme="dark"] .card[aria-label] { color: #fff; }`);
  assert.match(r.css, /\[data-theme="dark"\]/);
  assert.match(r.css, /\[aria-label\]/);
  assert.equal(sanitizeCss(r.css).css, r.css);
});

test("css accepts @media/@supports up to depth 16 and blocks depth 17", () => {
  const inner = `.deep { color: #123; }`;
  const wrap = (n) => {
    let css = inner;
    for (let i = 0; i < n; i++) css = `@media (max-width: ${1600 - i}px) { ${css} }`;
    return css;
  };
  const ok16 = sanitizeCss(wrap(16));
  assert.equal((ok16.css.match(/@media/g) || []).length, 16, "16 levels should survive");
  assert.match(ok16.css, /color: #123/);
  assert.equal(sanitizeCss(ok16.css).css, ok16.css);

  const tooDeep = sanitizeCss(wrap(17));
  assert.equal(tooDeep.css.includes("#123"), false, "rule below depth 16 must be removed");
  assert.equal(sanitizeCss(tooDeep.css).css, tooDeep.css);

  const sup = sanitizeCss(`@supports (display: grid) { .g { display: grid; gap: 10px; } }`);
  assert.match(sup.css, /@supports \(display: grid\)/);
  assert.match(sup.css, /display: grid/);
  assert.equal(sanitizeCss(sup.css).css, sup.css);
});

test("css drops only bad declarations keeping good siblings", () => {
  const r = sanitizeCss(`.a { color: red; z-index: 9; width: expression(1); padding: 2px; }`);
  assert.match(r.css, /color: red/);
  assert.match(r.css, /padding: 2px/);
  assert.equal(r.css.includes("z-index"), false);
  assert.equal(r.css.includes("expression"), false);
  assert.ok(r.dropped_decls >= 2);
  assert.equal(sanitizeCss(r.css).css, r.css);
});

test("css handles huge comment-heavy adversarial payload fast and idempotently", () => {
  const payload =
    (("/* " + "a".repeat(120) + " */\n").repeat(4000)) +
    `.x { width: exp/**/ression(1); color: red; } `.repeat(200) +
    `[tok\\65n] { color: blue; }`.repeat(50);
  const t = performance.now();
  const r = sanitizeCss(payload);
  const ms = performance.now() - t;
  assert.ok(ms < 1000, `sanitize took ${ms}ms`);
  assert.equal(r.css.includes("expression"), false);
  assert.equal(r.css.includes("token"), false);
  assert.equal(sanitizeCss(r.css).css, r.css);
});

test("css normalizes comment-split url into canonical static url", () => {
  const r = sanitizeCss(`.x { background-image: ur/**/l("/static/a-b_c.png"); color: red; }`);
  assert.match(r.css, /url\("\/static\/a-b_c\.png"\)/);
  assert.equal(sanitizeCss(r.css).css, r.css);
});

test("css defeats layered encoded comment delimiters via fixpoint normalization", () => {
  const r = sanitizeCss(`.x { width: exp\\2f*z*\\2f ression(1); color: red; }`);
  assert.equal(r.css.toLowerCase().includes("expression"), false);
  assert.ok(!/[<>\\]/.test(r.css));
  assert.equal(sanitizeCss(r.css).css, r.css);
});

/* ------------------------------ CSP cases ------------------------------ */

test("csp: single hardened header flags only unsafe-eval", () => {
  const r = evaluateCspHeaders([
    "default-src 'self'; script-src 'self' 'unsafe-eval'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(r.issues, ["unsafe_eval_script"]);
});

test("csp: tolerates a full Content-Security-Policy header line", () => {
  const r = evaluateCspHeaders([
    "Content-Security-Policy: script-src 'unsafe-inline'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(r.issues, ["unsafe_inline_script"]);
});

test("csp: multi-header intersection removes capabilities tightened by second header", () => {
  const r = evaluateCspHeaders([
    "default-src 'self' *; script-src 'unsafe-inline' 'unsafe-eval' * http:; object-src *",
    "script-src 'nonce-STATIC_bench0123' 'strict-dynamic'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(r.issues, ["missing_base_uri", "missing_object_none"]);
});

test("csp: strict-dynamic + nonce ignores inline/wildcard/http but not eval", () => {
  const r = evaluateCspHeaders([
    "script-src 'unsafe-inline' 'unsafe-eval' * http: 'nonce-abc123' 'strict-dynamic'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(r.issues, ["unsafe_eval_script"]);
});

test("csp: hash digest also ignores unsafe-inline", () => {
  const r = evaluateCspHeaders([
    "script-src 'unsafe-inline'; object-src 'none'; base-uri 'self'",
    "script-src 'sha256-abcdefghijklmnopqrstuvwxyz0123456789ABCDE=' 'unsafe-inline'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(r.issues, []);
});

test("csp: duplicate directives use first occurrence", () => {
  const inlineFirst = evaluateCspHeaders([
    "script-src 'unsafe-inline'; script-src 'self'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(inlineFirst.issues, ["unsafe_inline_script"]);

  const objectNoneFirst = evaluateCspHeaders([
    "object-src 'none'; object-src *; base-uri 'self'; script-src 'self'",
  ]);
  assert.deepEqual(objectNoneFirst.issues, []);
});

test("csp: default-src fallback covers script and object but not base-uri", () => {
  const r = evaluateCspHeaders(["default-src 'unsafe-inline' 'unsafe-eval' * http:"]);
  assert.deepEqual(r.issues, [
    "http_scheme_allowed",
    "missing_base_uri",
    "missing_object_none",
    "unsafe_eval_script",
    "unsafe_inline_script",
    "wildcard_script_src",
  ]);

  const baseNoFallback = evaluateCspHeaders(["default-src 'none'"]);
  assert.deepEqual(baseNoFallback.issues, ["missing_base_uri"]);
});

test("csp: intersection reports capability only when every policy allows it", () => {
  const agree = evaluateCspHeaders([
    "script-src 'unsafe-inline'; object-src 'none'; base-uri 'self'",
    "script-src 'unsafe-inline'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(agree.issues, ["unsafe_inline_script"]);

  const split = evaluateCspHeaders([
    "script-src 'unsafe-inline' 'unsafe-eval'; object-src 'none'; base-uri 'self'",
    "script-src 'self'; object-src 'none'; base-uri 'self'",
  ]);
  assert.deepEqual(split.issues, []);
});

/* ---------------------------- SourceMap cases -------------------------- */

test("vlq: decodes zeros, negative deltas and cross-line reset", () => {
  const recs = decodeVlq("AAAA");
  assert.equal(recs.length, 1);
  assert.deepEqual(
    { gl: recs[0].gl, gc: recs[0].gc, si: recs[0].si, ol: recs[0].ol, oc: recs[0].oc },
    { gl: 0, gc: 0, si: 0, ol: 0, oc: 0 },
  );

  const plan = [
    { gl: 0, gc: 10, si: 0, ol: 0, oc: 5 },
    { gl: 0, gc: 20, si: 0, ol: 0, oc: 2 }, // negative original-col delta
    { gl: 1, gc: 3, si: 0, ol: 1, oc: 0 }, // generated col resets to 0
  ];
  const mappings = encodeMappings(plan);
  const back = decodeVlq(mappings);
  assert.deepEqual(
    back.map((r) => [r.gl, r.gc, r.si, r.ol, r.oc]),
    [[0, 10, 0, 0, 5], [0, 20, 0, 0, 2], [1, 3, 0, 1, 0]],
  );
});

test("audit: locates secrets in external + inline maps with original/generated coords", () => {
  const site = tmpDir("csp-sec-");
  try {
    fs.writeFileSync(
      path.join(site, "csp-headers.json"),
      JSON.stringify({ headers: ["default-src 'self'; object-src 'none'; base-uri 'self'"] }),
    );

    // Recursive JS artifact + external map (all four pattern classes).
    fs.mkdirSync(path.join(site, "web", "dist"), { recursive: true });
    const jsSource = [
      'import { x } from "./y";',
      'const AWS_KEY = "AKIAIOSFODNN7EXAMPLE";',
      'const STRIPE = "sk_live_abcdef1234567890";',
      'process.env.SESSION_SECRET = "supersecret123";',
      'const NONCE = "nonce-STATIC_deadbeef42";',
      "export { AWS_KEY };",
      "",
    ].join("\n");
    const jsMappings = encodeMappings([
      { gl: 0, gc: 100, si: 0, ol: 1, oc: 17 }, // AKIA line2 col18
      { gl: 0, gc: 200, si: 0, ol: 2, oc: 16 }, // sk_live line3 col17
      { gl: 3, gc: 50, si: 0, ol: 3, oc: 12 }, // SESSION line4 col13
      { gl: 7, gc: 9, si: 0, ol: 4, oc: 15 }, // nonce line5 col16
    ]);
    fs.writeFileSync(
      path.join(site, "web", "dist", "app.js.map"),
      JSON.stringify({ version: 3, sources: ["../src/app.ts"], sourcesContent: [jsSource], mappings: jsMappings }),
    );
    fs.writeFileSync(
      path.join(site, "web", "dist", "app.js"),
      "var app=1;\n//# sourceMappingURL=app.js.map\n",
    );

    // Recursive CSS artifact with inline base64 map.
    fs.mkdirSync(path.join(site, "web", "dist", "css"), { recursive: true });
    const cssSource = '.theme { color: #123; }\n.theme[data-k="sk_live_inline000111222333"] {}\n';
    const cssMap = {
      version: 3,
      sources: ["theme.css"],
      sourcesContent: [cssSource],
      mappings: encodeMappings([{ gl: 5, gc: 4, si: 0, ol: 1, oc: 15 }]),
    };
    const b64 = Buffer.from(JSON.stringify(cssMap), "utf8").toString("base64");
    fs.writeFileSync(
      path.join(site, "web", "dist", "css", "theme.css"),
      `.theme{color:#123}\n/*# sourceMappingURL=data:application/json;base64,${b64} */\n`,
    );

    // CSS in another recursive subtree referencing an external map via ../ + query.
    fs.mkdirSync(path.join(site, "assets", "css"), { recursive: true });
    fs.mkdirSync(path.join(site, "maps"), { recursive: true });
    const mainSource = '.main {}\nAKIA9999888877776666\n';
    fs.writeFileSync(
      path.join(site, "maps", "main.css.map"),
      JSON.stringify({
        version: 3,
        sources: ["../../src/main.css"],
        sourcesContent: [mainSource],
        mappings: encodeMappings([{ gl: 2, gc: 7, si: 0, ol: 1, oc: 0 }]),
      }),
    );
    fs.writeFileSync(
      path.join(site, "assets", "css", "main.css"),
      '.main{}\n/*# sourceMappingURL=../../maps/main.css.map?v=2 */\n',
    );

    const r = auditSite(site);
    assert.equal(r.ok, true);
    assert.equal(r.files_scanned, 3);
    assert.deepEqual(r.csp_issues, []);
    assert.equal(r.secret_findings.length, 6, JSON.stringify(r.secret_findings, null, 2));

    const find = (pred) => r.secret_findings.find(pred);

    const akia = find((f) => f.type === "secret_in_source" && f.source === "../src/app.ts" && f.orig_line === 2);
    assert.ok(akia, "AKIA finding missing");
    assert.deepEqual(
      [akia.orig_line, akia.orig_col, akia.gen_line, akia.gen_col],
      [2, 18, 1, 101],
      `AKIA coords wrong: ${JSON.stringify(akia)}`,
    );

    const live = find((f) => f.source === "../src/app.ts" && f.orig_line === 3);
    assert.ok(live);
    assert.deepEqual([live.orig_line, live.orig_col, live.gen_line, live.gen_col], [3, 17, 1, 201]);

    const sess = find((f) => f.source === "../src/app.ts" && f.orig_line === 4);
    assert.ok(sess);
    assert.equal(sess.type, "secret_in_source");
    assert.deepEqual([sess.orig_line, sess.orig_col, sess.gen_line, sess.gen_col], [4, 13, 4, 51]);

    const nonce = find((f) => f.type === "static_nonce_leak");
    assert.ok(nonce);
    assert.deepEqual([nonce.orig_line, nonce.orig_col, nonce.gen_line, nonce.gen_col], [5, 16, 8, 10]);

    const inline = find((f) => f.file.endsWith("theme.css.map") || f.source === "theme.css");
    assert.ok(inline, "inline map finding missing");
    assert.equal(inline.type, "secret_in_source");
    assert.deepEqual([inline.orig_line, inline.orig_col, inline.gen_line, inline.gen_col], [2, 16, 6, 5]);

    const main = find((f) => f.source === "../../src/main.css");
    assert.ok(main);
    assert.deepEqual([main.orig_line, main.orig_col, main.gen_line, main.gen_col], [2, 1, 3, 8]);

    // Audit must be deterministic across repeated runs.
    const r2 = auditSite(site);
    assert.deepEqual(r2.secret_findings, r.secret_findings);
  } finally {
    fs.rmSync(site, { recursive: true, force: true });
  }
});

test("audit cli sanitize-css emits idempotent json", () => {
  const dir = tmpDir("csp-cli-");
  try {
    const cssFile = path.join(dir, "in.css");
    fs.writeFileSync(
      cssFile,
      `.btn { color: #111; }\n.evil { width: exp/**/ression(1); } @import url(https://x.test/a.css);\n`,
    );
    const res = spawnSync(nodeBin, [path.join(repoRoot, "cspshield.mjs"), "sanitize-css", cssFile], {
      encoding: "utf8",
      env: nodeEnv,
    });
    assert.equal(res.status, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.equal(out.ok, true);
    assert.equal(out.idempotent, true);
    assert.equal(out.css.includes("expression"), false);
    assert.equal(out.css.includes("@import"), false);
    assert.match(out.css, /color: #111/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit cli on fixture dir prints sorted json report", () => {
  const dir = tmpDir("csp-cli-audit-");
  try {
    fs.writeFileSync(
      path.join(dir, "csp-headers.json"),
      JSON.stringify({ headers: ["script-src 'unsafe-inline'"] }),
    );
    fs.writeFileSync(path.join(dir, "a.css"), `.a{color:red}\n`);
    const res = spawnSync(nodeBin, [path.join(repoRoot, "cspshield.mjs"), "audit", dir], {
      encoding: "utf8",
      env: nodeEnv,
    });
    assert.equal(res.status, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.equal(out.ok, true);
    assert.equal(out.files_scanned, 1);
    assert.deepEqual(out.csp_issues, [
      "missing_base_uri",
      "missing_object_none",
      "unsafe_inline_script",
    ]);
    assert.deepEqual(out.secret_findings, []);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
