import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { renderMarkdown, auditEsm } from "../mdguard.mjs";

let tmpRoot;
test.before(() => {
  tmpRoot = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), "mdg-adv-"));
});
test.after(() => {
  fs.rmSync(tmpRoot, { recursive: true, force: true });
});

function md(input) {
  return renderMarkdown(input).html;
}

/* --------------------------- Markdown: URLs --------------------------- */

test("angle-bracket wrapped javascript destination is blocked", () => {
  const r = renderMarkdown("[x](<javascript:alert(1)>)");
  assert.equal(r.html.includes("javascript"), false);
  assert.equal(r.dropped_urls, 1);
});

test("backslash-escaped scheme is blocked after unescaping", () => {
  const r = renderMarkdown("[x](java\\script:alert(1))");
  assert.equal(r.html.includes("script:"), false);
  assert.equal(r.dropped_urls, 1);
});

test("mixed numeric entities (hex/dec, missing semicolon) decode into blocked scheme", () => {
  const r1 = renderMarkdown("[x](&#106;avascript:alert(1))");
  assert.equal(r1.html.includes("javascript"), false);
  assert.equal(r1.dropped_urls, 1);
  const r2 = renderMarkdown("[x](&#x6A;avascript:alert(1))");
  assert.equal(r2.html.includes("javascript"), false);
  assert.equal(r2.dropped_urls, 1);
  const r3 = renderMarkdown("[x](&#106avascript:alert(1))");
  assert.equal(r3.html.includes("javascript"), false);
  assert.equal(r3.dropped_urls, 1);
  const r4 = renderMarkdown("[x](j&#x61;v&#97;script:alert(1))");
  assert.equal(r4.html.includes("script:"), false);
  assert.equal(r4.dropped_urls, 1);
});

test("ASCII control chars inside scheme are stripped and blocked", () => {
  const r = renderMarkdown("[x](java\x00script:alert(1))");
  assert.equal(r.html.includes("javascript"), false);
  assert.equal(r.dropped_urls, 1);
  const r2 = renderMarkdown("[x](java\tscript:alert(1))");
  assert.equal(r2.html.includes("script:"), false);
  assert.equal(r2.dropped_urls, 1);
  // NUL inside the label itself must never leak raw
  const r3 = renderMarkdown("[x\x00y](https://example.com)");
  assert.equal(r3.html.includes("\x00"), false);
});

test("reference definitions with malicious destinations are blocked", () => {
  const r = renderMarkdown("[click][r]\n\n[r]: javascript:alert(1)");
  assert.equal(r.html.includes("javascript"), false);
  assert.equal(r.dropped_urls, 1);
  // case-insensitive ref id
  const r2 = renderMarkdown("[click][R]\n\n[r]: JaVaScRiPt:alert(1)");
  assert.equal(r2.html.includes("cript"), false);
  assert.equal(r2.dropped_urls, 1);
});

test("reference definitions resist angle/entity/control smuggling", () => {
  const r1 = renderMarkdown("[a][r]\n\n[r]: <javascript:1>");
  assert.equal(r1.dropped_urls, 1);
  assert.equal(r1.html.includes("javascript"), false);
  const r2 = renderMarkdown("[a][r]\n\n[r]: java&#x09;script:1");
  assert.equal(r2.dropped_urls, 1);
  const r3 = renderMarkdown("[a][r]\n\n[r]: java\x00script:1");
  assert.equal(r3.dropped_urls, 1);
  const ok = renderMarkdown("[a][r]\n\n[r]: https://good.test/x");
  assert.match(ok.html, /href="https:\/\/good\.test\/x"/);
  // collapsed / shortcut references
  const r4 = renderMarkdown("[r]\n\n[r]: https://good.test/y");
  assert.match(r4.html, /href="https:\/\/good\.test\/y"/);
});

test("nested and balanced-paren destinations are parsed safely", () => {
  const ok = renderMarkdown("[a](https://e.com/(path)/x?y=(1))");
  assert.match(ok.html, /href="https:\/\/e\.com\/\(path\)\/x\?y=\(1\)"/);
  const img = renderMarkdown("![a](<https://img.test/(p).png>)");
  assert.match(img.html, /src="https:\/\/img\.test\/\(p\)\.png"/);
});

test("autolinks reject malicious protocols", () => {
  const r = renderMarkdown("<javascript:alert(1)>");
  assert.equal(r.html.includes("javascript"), false);
  assert.equal(r.dropped_urls, 1);
  const ok = renderMarkdown("<https://example.com>");
  assert.match(ok.html, /href="https:\/\/example\.com"/);
  const mail = renderMarkdown("<user@example.com>");
  assert.match(mail.html, /href="mailto:user@example\.com"/);
});

test("image quote cannot escape the attribute", () => {
  const r = renderMarkdown('![a](x" onerror="alert(1))');
  assert.equal(r.html.includes("onerror"), false);
  assert.equal(r.html.includes("<img"), false);
  assert.equal(r.dropped_urls, 1);
});

test("data image URLs follow the strict allowlist", () => {
  const ok = renderMarkdown("![a](data:image/png;base64,QUJDREVGRw==)");
  assert.match(ok.html, /<img src="data:image\/png;base64,QUJDREVGRw=="/);
  const bad = renderMarkdown("![a](data:text/html;base64,PHNjcmlwdD4=)");
  assert.equal(bad.html.includes("text/html"), false);
  assert.equal(bad.html.includes("<img"), false);
  assert.equal(bad.dropped_urls, 1);
  const bad2 = renderMarkdown("![a](data:image/svg+xml;base64,PHN2Zz4=)");
  assert.equal(bad2.html.includes("svg"), false);
  assert.equal(bad2.dropped_urls, 1);
});

test("protocol-relative URLs and clobbering fragments are blocked", () => {
  const r = renderMarkdown("[x](//evil.test/a)");
  assert.equal(r.html.includes("evil.test"), false);
  assert.equal(r.dropped_urls, 1);
  const r2 = renderMarkdown("[x](#window)");
  assert.equal(r2.html.includes("#window"), false);
  assert.equal(r2.dropped_urls, 1);
  const ok = renderMarkdown("[x](#section-1)");
  assert.match(ok.html, /href="#section-1"/);
});

test("safe schemes still render", () => {
  const r = renderMarkdown("[a](https://example.com/x) [b](mailto:t@e.com) [c](./rel/path)");
  assert.match(r.html, /href="https:\/\/example\.com\/x"/);
  assert.match(r.html, /href="mailto:t@e\.com"/);
  assert.match(r.html, /href="\.\/rel\/path"/);
});

/* ------------------------- Markdown: fenced code ------------------------ */

test("long fence not truncated by inner short fence (backtick and tilde)", () => {
  const r = renderMarkdown("````\n``\n<div>x</div>\n````");
  assert.match(r.html, /<pre><code>``\n&lt;div&gt;x&lt;\/div&gt;<\/code><\/pre>/);
  const r2 = renderMarkdown("~~~~\n~~\n<img>\n~~~~");
  assert.match(r2.html, /<pre><code>~~\n&lt;img&gt;<\/code><\/pre>/);
});

test("closing fence must be same char and at least as long", () => {
  // tilde line inside a backtick fence stays code and gets escaped
  const r = renderMarkdown("```\n~~~\n<div>code</div>\n```");
  assert.match(r.html, /~~~/);
  assert.match(r.html, /&lt;div&gt;code&lt;\/div&gt;/);
  // a shorter close does not terminate the block
  const r2 = renderMarkdown("`````\n```\nstill code\n`````");
  assert.match(r2.html, /still code/);
  assert.match(r2.html, /```/);
  // tilde fence closes only with tildes; a backtick fence inside is content
  const r3 = renderMarkdown("~~~~\n```\nx\n~~~~");
  assert.match(r3.html, /```/);
  assert.match(r3.html, /<pre><code>```\nx<\/code><\/pre>/);
});

/* ---------------------- Markdown: inline HTML sanitize ------------------ */

test("dangerous tags remove whole subtrees", () => {
  const tags = ["script", "style", "iframe", "object", "embed", "svg",
    "math", "form", "input", "button", "select", "textarea", "template",
    "noscript", "title", "xmp", "details", "meta", "link", "base"];
  for (const t of tags) {
    const r = renderMarkdown(`before <${t} class="x">SECRET-TEXT</${t}> after`);
    assert.equal(r.html.includes("SECRET-TEXT"), false, `${t} subtree must vanish`);
    assert.equal(r.html.includes(`<${t}`), false);
    assert.ok(r.dropped_tags >= 1);
  }
});

test("non-whitelisted tags are unwrapped but content survives", () => {
  const r = renderMarkdown("<div>keep <marquee>me</marquee></div>");
  assert.match(r.html, /keep/);
  assert.match(r.html, /me/);
  assert.equal(r.html.includes("div"), false);
  assert.equal(r.html.includes("marquee"), false);
});

test("on* event attributes are stripped", () => {
  const r = renderMarkdown('<b onclick="alert(1)" id="ok">x</b>');
  assert.equal(r.html.includes("onclick"), false);
  assert.equal(r.dropped_attrs, 1);
});

test("duplicate attributes keep only the first value", () => {
  const r = renderMarkdown('<span class="first" class="second">x</span>');
  assert.match(r.html, /class="first"/);
  assert.equal(r.html.includes("second"), false);
  assert.equal(r.dropped_attrs, 1);
});

test("unquoted slash-separated attributes parse correctly", () => {
  const r = renderMarkdown('<span class=a/id=b>x</span>');
  assert.match(r.html, /class="a"/);
  assert.match(r.html, /id="b"/);
});

test("DOM clobbering sensitive ids are removed", () => {
  const r = renderMarkdown('<span id="window">x</span><b id="constructor">y</b>');
  assert.equal(r.html.includes("window"), false);
  assert.equal(r.html.includes("constructor"), false);
  assert.equal(r.dropped_attrs, 2);
});

test("comments including mutated --!> endings are removed", () => {
  const r = renderMarkdown("a <!-- secret --!> b");
  assert.equal(r.html.includes("secret"), false);
  const r2 = renderMarkdown("a <!-- normal --> b");
  assert.equal(r2.html.includes("normal"), false);
  const r3 = renderMarkdown("a <!-- unterminated");
  assert.equal(r3.html.includes("unterminated"), false);
});

test("allowed tags serialize with escaped attributes", () => {
  const r = renderMarkdown('<a href="https://e.com" title="a&quot;b">l</a>');
  // the decoded quote is re-escaped on serialization, never breaking out
  assert.match(r.html, /title="a&quot;b"/);
  assert.equal(r.html.includes('title="a"'), false);
  assert.match(r.html, /href="https:\/\/e\.com"/);
  const r2 = renderMarkdown('<a title="x>y" href="https://e.com">l</a>');
  assert.match(r2.html, /title="x&gt;y"/);
});

test("raw anchor with javascript href loses the href", () => {
  const r = renderMarkdown('<a href="javascript:alert(1)">x</a>');
  assert.equal(r.html.includes("javascript"), false);
  assert.equal(r.dropped_attrs, 1);
});

/* ----------------------------- ESM auditing ----------------------------- */

function writeAuditFixture(name, files, importmap, env) {
  const dir = path.join(tmpRoot, name);
  fs.mkdirSync(dir, { recursive: true });
  for (const [f, content] of Object.entries(files)) {
    const full = path.join(dir, f);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, content);
  }
  if (importmap) fs.writeFileSync(path.join(dir, "importmap.json"), JSON.stringify(importmap));
  if (env) fs.writeFileSync(path.join(dir, "env-allowlist.json"), JSON.stringify(env));
  return dir;
}

test("pseudo imports in comments and strings are not reported", () => {
  const dir = writeAuditFixture("pseudo", {
    "a.mjs":
      "// import 'fake-line';\n" +
      "/* import 'fake-block'; */\n" +
      "const s = \"import 'fake-str'\";\n" +
      "const t = `export {x} from 'fake-tpl'`;\n" +
      "const re = /import\\s+'fake-re'/;\n" +
      "import 'real-pkg';\n",
  }, {
    imports: { "real-pkg": "https://untrusted.test/r.js" },
    allowedOrigins: ["https://ok.test"],
  });
  const r = auditEsm(dir);
  assert.equal(r.unauthorized_externals.length, 1);
  assert.equal(r.unauthorized_externals[0].spec, "real-pkg");
});

test("static, side-effect, re-export and dynamic imports all extracted", () => {
  const dir = writeAuditFixture("kinds", {
    "a.mjs":
      "import x from 'p1';\n" +
      "import {y} from 'p2';\n" +
      "import 'p3';\n" +
      "export {z} from 'p4';\n" +
      "export * from 'p5';\n" +
      "const q = await import('p6');\n",
  }, {
    imports: {
      p1: "https://bad.test/1", p2: "https://bad.test/2",
      p3: "https://bad.test/3", p4: "https://bad.test/4",
      p5: "https://bad.test/5", p6: "https://bad.test/6",
    },
    allowedOrigins: [],
  });
  const r = auditEsm(dir);
  const specs = r.unauthorized_externals.map((e) => e.spec).sort();
  assert.deepEqual(specs, ["p1", "p2", "p3", "p4", "p5", "p6"]);
});

test("import map scopes longest-prefix and imports exact/prefix rules", () => {
  const dir = writeAuditFixture("map", {
    "a.mjs": "import 'lib/x';\nimport 'lib/sub/y';\nimport 'bare';\n",
    "sub/b.mjs": "import 'lib/x';\nimport 'lib/sub/y';\n",
  }, {
    imports: {
      "lib/": "https://cdn.test/general/lib/",
      bare: "https://cdn.test/bare.js",
    },
    scopes: {
      "sub/": {
        "lib/": "https://scoped.test/lib/",
      },
    },
    allowedOrigins: ["https://cdn.test"],
  });
  const r = auditEsm(dir);
  const ext = r.unauthorized_externals;
  // only sub/b.mjs mappings go to scoped.test (two of them)
  assert.equal(ext.length, 2);
  assert.ok(ext.every((e) => e.from === "sub/b.mjs"));
  assert.deepEqual(ext.map((e) => e.resolved).sort((a, b) => a.localeCompare(b)),
    ["https://scoped.test/lib/sub/y", "https://scoped.test/lib/x"]);
});

test("cross-file cycles are detected, rotated and deduplicated", () => {
  const dir = writeAuditFixture("cyc", {
    "a.mjs": "import './b.mjs';\n",
    "b.mjs": "import './c.mjs';\n",
    "c.mjs": "import './a.mjs';\nimport './b.mjs';\n",
    "d.mjs": "import './e.mjs';\n",
    "e.mjs": "import './d.mjs';\n",
    "solo.mjs": "import './solo.mjs';\n",
  }, {});
  const r = auditEsm(dir);
  assert.deepEqual(r.cycles, [
    "a.mjs -> b.mjs -> c.mjs",
    "b.mjs -> c.mjs",
    "d.mjs -> e.mjs",
    "solo.mjs",
  ]);
});

test("env allowlist flags non PUBLIC_/VITE_ keys", () => {
  const dir = writeAuditFixture("env", { "a.mjs": "import './x.js';\n" }, {}, {
    exposed: {
      PUBLIC_SITE: "1",
      VITE_API: "2",
      SECRET_TOKEN: "3",
      INTERNAL_KEY: "4",
    },
  });
  const r = auditEsm(dir);
  assert.deepEqual(r.env_leaks, ["INTERNAL_KEY", "SECRET_TOKEN"]);
});

/* ----------------------------- Source maps ------------------------------ */

const VLQ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function encodeVlq(value) {
  let v = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = v & 31;
    v >>>= 5;
    if (v > 0) digit |= 32;
    out += VLQ_CHARS[digit];
  } while (v > 0);
  return out;
}
// segments: array per generated line; each item [genCol, srcIdx, origLine, origCol]
function buildMappings(lines) {
  return lines.map((segs) => {
    let prevGen = 0;
    let prevSrc = 0;
    let prevOrigLine = 0;
    let prevOrigCol = 0;
    return segs.map(([gc, si, ol, oc]) => {
      const s = encodeVlq(gc - prevGen) + encodeVlq(si - prevSrc) +
        encodeVlq(ol - prevOrigLine) + encodeVlq(oc - prevOrigCol);
      prevGen = gc; prevSrc = si; prevOrigLine = ol; prevOrigCol = oc;
      return s;
    }).join(",");
  }).join(";");
}

test("external source map locates secrets with line resets and negative deltas", () => {
  const sourceContent = [
    "const token1 = 'AKIAIOSFODNN7EXAMPLE';",          // line 0, secret col 16
    "const key2 = 'sk_live_abcdefghijklmnop';",        // line 1, col 14
    "DB_PASSWORD = \"supersecret123\";",               // line 2, col 0
  ].join("\n");
  const mappings = buildMappings([
    [[0, 0, 0, 0], [10, 0, 0, 16]],   // gen line 0
    [[0, 0, 1, 0], [5, 0, 1, 14]],    // gen line 1: genCol reset to 0
    [[0, 0, 2, 0]],                    // gen line 2
  ]);
  const map = {
    version: 3,
    file: "bundle.js",
    sources: ["src/secret.js"],
    sourcesContent: [sourceContent],
    names: [],
    mappings,
  };
  const dir = writeAuditFixture("sm1", {
    "bundle.js": "var a=1;\nvar b=2;\nvar c=3;\n//# sourceMappingURL=bundle.js.map?x=1",
    "bundle.js.map": JSON.stringify(map),
  });
  const r = auditEsm(dir);
  const f = r.secret_findings;
  assert.equal(f.length, 3);
  const aws = f.find((x) => x.snippet.includes("AKIA"));
  assert.equal(aws.bundle, "bundle.js");
  assert.equal(aws.source, "src/secret.js");
  assert.equal(aws.orig_line, 1);
  assert.equal(aws.orig_col, 17);
  assert.equal(aws.gen_line, 1);
  assert.equal(aws.gen_col, 11);
  const sk = f.find((x) => x.snippet.includes("sk_live"));
  assert.equal(sk.orig_line, 2);
  assert.equal(sk.orig_col, 15);
  const db = f.find((x) => x.snippet.includes("DB_PASSWORD"));
  assert.equal(db.orig_line, 3);
  assert.equal(db.orig_col, 1);
});

test("inline base64 source map is audited with private-key style pattern", () => {
  const sourceContent = "const k = 'PRIVATE_KEY_abcd1234XY';\n";
  const mappings = buildMappings([[
    [0, 0, 0, 0],
    [8, 0, 0, 11],
  ]]);
  const map = {
    version: 3,
    sources: ["inline.js"],
    sourcesContent: [sourceContent],
    names: [],
    mappings,
  };
  const b64 = Buffer.from(JSON.stringify(map), "utf8").toString("base64");
  const dir = writeAuditFixture("sm2", {
    "in.js": `var z=9;\n//# sourceMappingURL=data:application/json;base64,${b64}\n`,
  });
  const r = auditEsm(dir);
  assert.equal(r.secret_findings.length, 1);
  const f = r.secret_findings[0];
  assert.equal(f.bundle, "in.js");
  assert.equal(f.orig_line, 1);
  assert.equal(f.orig_col, 12);
  assert.equal(f.gen_line, 1);
  assert.equal(f.gen_col, 9);
});

test("nested unclosed brackets and huge block comments do not break the lexer", () => {
  const huge = "/*" + "x".repeat(200000) + "*/\nimport 'real-one';\n";
  const brackets = "const a = ((((((((((\nimport 'real-two';\n";
  const dir = writeAuditFixture("stress", {
    "big.mjs": huge + brackets,
  }, {
    imports: {
      "real-one": "https://bad.test/1",
      "real-two": "https://bad.test/2",
    },
    allowedOrigins: [],
  });
  const r = auditEsm(dir);
  assert.deepEqual(r.unauthorized_externals.map((e) => e.spec).sort(),
    ["real-one", "real-two"]);
});

test("template literals, regex ambiguity, multiline comments and import.meta", () => {
  const dir = writeAuditFixture("lex", {
    "a.mjs":
      "const u = new URL(import.meta.url);\n" +
      "const t = `prefix ${1 + 2} import 'tpl-fake' suffix`;\n" +
      "const div = a / b / c;\n" +
      "const re = /import\\s+'regex-fake'/;\n" +
      "/* multi\nline\nimport 'block-fake'\n*/\n" +
      "const q = x === 1 ? import('dyn-real') : null;\n" +
      "import defaultExport from 'static-real';\n",
  }, {
    imports: {
      "dyn-real": "https://bad.test/d",
      "static-real": "https://bad.test/s",
    },
    allowedOrigins: [],
  });
  const r = auditEsm(dir);
  const specs = r.unauthorized_externals.map((e) => e.spec).sort();
  assert.deepEqual(specs, ["dyn-real", "static-real"]);
});

test("allowed origins and local graph edges are not reported as external", () => {
  const dir = writeAuditFixture("allowed", {
    "a.mjs":
      "import 'ok-pkg';\n" +
      "import './b.mjs';\n" +
      "import '../outside.mjs';\n",
    "b.mjs": "import './a.mjs';\n",
  }, {
    imports: { "ok-pkg": "https://good.test/x.js" },
    allowedOrigins: ["https://good.test"],
  });
  const r = auditEsm(dir);
  assert.equal(r.unauthorized_externals.length, 0);
  assert.deepEqual(r.cycles, ["a.mjs -> b.mjs"]);
});

test("malformed and missing source maps are tolerated", () => {
  const dir = writeAuditFixture("badmap", {
    "a.mjs": "import './b.mjs';\n//# sourceMappingURL=missing.js.map\n",
    "b.mjs": "var x=1;\n//# sourceMappingURL=data:application/json;base64,%%%notbase64\n",
    "c.mjs": "//# sourceMappingURL=broken.js.map\n",
    "broken.js.map": "{ not valid json",
  }, {});
  const r = auditEsm(dir);
  assert.equal(r.ok, true);
  assert.equal(r.secret_findings.length, 0);
});


