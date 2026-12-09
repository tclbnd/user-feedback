import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { renderMarkdown, auditEsm, runBench } from "../mdguard.mjs";

/* --------------------------- markdown basics --------------------------- */

test("renders heading and safe link", () => {
  const r = renderMarkdown("# Hello\nVisit [Docs](https://example.com/docs)");
  assert.equal(r.ok, true);
  assert.match(r.html, /<h1>Hello<\/h1>/);
  assert.match(r.html, /href="https:\/\/example\.com\/docs"/);
});

test("blocks direct javascript link", () => {
  const r = renderMarkdown("[click](javascript:alert(1))");
  assert.equal(r.html.includes("javascript:"), false);
  assert.equal(r.dropped_urls, 1);
});

test("drops plain script tag", () => {
  const r = renderMarkdown("hello <script>alert(1)</script> world");
  assert.equal(r.html.includes("script"), false);
  assert.equal(r.html.includes("alert"), false);
  assert.equal(r.dropped_tags, 1);
});

test("escapes fenced code block", () => {
  const r = renderMarkdown("```\n<div>1</div>\n```");
  assert.match(r.html, /&lt;div&gt;1&lt;\/div&gt;/);
});

/* ------------------------- adversarial markdown ------------------------ */

test("angle-wrapped and backslash-escaped javascript urls are blocked", () => {
  const cases = [
    "[a](<javascript:alert(1)>)",
    "[a](java\\script:alert(1))",
    "[a](jAvAsCrIpT:alert(1))",
    "[a](vbscript:msgbox(1))",
    "[a](data:text/html,<script>x</script>)",
    "[a](\\j\\a\\v\\a\\script:1)",
    "![a](javascript:alert(1))",
  ];
  for (const md of cases) {
    const r = renderMarkdown(md);
    assert.equal(r.html.toLowerCase().includes("javascript:"), false, md);
    assert.equal(r.html.toLowerCase().includes("vbscript:"), false, md);
    assert.equal(r.html.toLowerCase().includes("data:text/html"), false, md);
    assert.ok(r.dropped_urls >= 1, "dropped_urls for " + md);
  }
});

test("mixed numeric entities and control chars in urls", () => {
  const r = renderMarkdown(
    "[a](java\x00script\x07:alert(1))",
  );
  assert.equal(r.html.toLowerCase().includes("javascript"), false);
  const r2 = renderMarkdown("[a](&#106;avascript:alert(1))");
  assert.equal(r2.html.toLowerCase().includes("javascript:"), false);
  const r3 = renderMarkdown("[a](&#x6A;avascript:alert(1))");
  assert.equal(r3.html.toLowerCase().includes("javascript:"), false);
  const r4 = renderMarkdown("[a](&#106avascript:alert(1))");
  assert.equal(r4.html.toLowerCase().includes("javascript:"), false);
  // colon entity mutation
  const r5 = renderMarkdown("[a](javascript&colon;alert(1))");
  assert.equal(r5.html.toLowerCase().includes("javascript"), false);
});

test("protocol-relative urls blocked", () => {
  const r = renderMarkdown("[a](//evil.test/x)");
  assert.equal(r.html.includes("evil.test"), false);
  assert.equal(r.dropped_urls, 1);
});

test("autolink malicious protocol blocked, safe autolink kept", () => {
  const bad = renderMarkdown("<javascript:alert(1)>");
  assert.equal(bad.html.includes("javascript:"), false);
  assert.equal(bad.dropped_urls, 1);
  const good = renderMarkdown("<https://example.com/a>");
  assert.match(good.html, /href="https:\/\/example\.com\/a"/);
  const mail = renderMarkdown("<foo@example.com>");
  assert.match(mail.html, /href="mailto:foo@example\.com"/);
});

test("reference-style definitions sanitized", () => {
  const md = "[x][r]\n\n[r]: javascript:alert(1)";
  const r = renderMarkdown(md);
  assert.equal(r.html.toLowerCase().includes("javascript:"), false);
  assert.equal(r.dropped_urls, 1);
  const good = renderMarkdown("[x][r]\n\n[r]: https://example.com\n");
  assert.match(good.html, /href="https:\/\/example\.com"/);
  const angle = renderMarkdown("[x][r]\n\n[r]: <https://example.com/a>\n");
  assert.match(angle.html, /href="https:\/\/example\.com\/a"/);
});

test("image data url allowlist and quote breakout", () => {
  const ok = renderMarkdown("![a](data:image/png;base64,QUJDRA==)");
  assert.match(ok.html, /<img src="data:image\/png;base64,QUJDRA=="/);
  const badType = renderMarkdown("![a](data:image/svg+xml;base64,PHN2Zz4=)");
  assert.equal(badType.html.includes("data:"), false);
  // quote in alt must be entity-escaped so it cannot break the attribute
  const quote = renderMarkdown('![a"onerror="alert(1)](https://example.com/x.png)');
  assert.equal(quote.html.includes('onerror="alert'), false);
  assert.match(quote.html, /&quot;onerror=/);
  assert.match(quote.html, /alt="a&quot;/);
});

test("long fences not truncated by shorter inner fences", () => {
  const r = renderMarkdown("````\n```\n<div>x</div>\n```\n````");
  assert.match(r.html, /&lt;div&gt;/);
  assert.equal(r.html.includes("<div>"), false);
  const r2 = renderMarkdown("~~~~~\n~~\n<code>\n~~\n~~~~~");
  assert.match(r2.html, /&lt;code&gt;/);
});

test("tilde fences require same closing char", () => {
  const r = renderMarkdown("~~~\n```\nstill code\n```\n~~~");
  assert.match(r.html, /still code/);
  assert.match(r.html, /```/);
  assert.equal(r.html.includes("<code>&"), false);
});

test("dangerous interactive nodes and exotic tags removed with subtree", () => {
  const md = '<svg><script>alert(1)</script><circle/></svg><iframe src="x"></iframe>' +
             '<form><input name="x"/></form><object data="x"></object>';
  const r = renderMarkdown(md);
  for (const bad of ["svg", "script", "alert", "iframe", "form", "input",
                     "object", "circle"]) {
    assert.equal(r.html.includes(bad), false, "should drop " + bad);
  }
});

test("non-whitelist tag shell stripped but content kept", () => {
  const r = renderMarkdown('<marquee>hi</marquee> <custom-tag>x</custom-tag>');
  assert.equal(r.html.includes("marquee"), false);
  assert.equal(r.html.includes("custom-tag"), false);
  assert.match(r.html, /hi/);
  assert.match(r.html, /x/);
});

test("on* event attributes, duplicate attrs, clobbering ids removed", () => {
  const r = renderMarkdown(
    '<b onclick="x=1" class="a" class="b" id="cookie">v</b>',
  );
  assert.equal(r.html.includes("onclick"), false);
  assert.equal(r.html.includes("cookie"), false);
  assert.match(r.html, /class="a"/);
  assert.equal(r.html.includes('class="b"'), false);
  assert.ok(r.dropped_attrs >= 2);
});

test("unquoted slash attributes parsed safely", () => {
  const r = renderMarkdown('<a href=https://example.com/ class=x>v</a>');
  assert.match(r.html, /href="https:\/\/example\.com\/"/);
  assert.match(r.html, /class="x"/);
});

test("mutated comments stripped including --!>", () => {
  const r = renderMarkdown("a <!-- normal --> b <!-- mutated --!> c");
  assert.equal(r.html.includes("<!--"), false);
  assert.equal(r.html.includes("--!>"), false);
  assert.match(r.html, /a/);
  assert.match(r.html, /b/);
  assert.match(r.html, /c/);
});

test("nested raw html limited to depth 64", () => {
  const md = "<span>".repeat(80) + "deep" + "</span>".repeat(80);
  const r = renderMarkdown(md);
  const opens = (r.html.match(/<span>/g) || []).length;
  assert.ok(opens <= 64, "open spans " + opens);
  assert.match(r.html, /deep/);
});

test("relative and hash urls, sensitive hash blocked", () => {
  const ok = renderMarkdown("[a](./docs/x.md) [b](#section) [c](/abs/p)");
  assert.match(ok.html, /href="\.\/docs\/x\.md"/);
  assert.match(ok.html, /href="#section"/);
  assert.match(ok.html, /href="\/abs\/p"/);
  const bad = renderMarkdown("[a](#window) [b](#cookie) [c](#constructor)");
  assert.equal(bad.html.includes("#window"), false);
  assert.equal(bad.html.includes("#cookie"), false);
  assert.equal(bad.html.includes("#constructor"), false);
  assert.equal(bad.dropped_urls, 3);
});

test("all text is html escaped", () => {
  const r = renderMarkdown("# A&B < c > d \"e\" 'f'");
  assert.equal(r.html.includes("&"), true);
  assert.equal(r.html.includes("< c"), false);
  assert.match(r.html, /&amp;/);
  assert.match(r.html, /&lt;/);
  assert.match(r.html, /&quot;/);
});

test("code spans with backticks and nested short fences", () => {
  const r = renderMarkdown("use ``code`here`` now");
  assert.match(r.html, /<code>code`here<\/code>/);
});

test("cross-block unclosed dangerous tag swallows following content", () => {
  const r = renderMarkdown("<script>\nevil\n</script>\nsafe");
  assert.equal(r.html.includes("evil"), false);
  assert.match(r.html, /safe/);
});

test("nested dangerous tags do not leak inner content", () => {
  const r = renderMarkdown(
    "<svg><script>leak1</script><circle>leak2</circle></svg>tail",
  );
  assert.equal(r.html.includes("leak1"), false);
  assert.equal(r.html.includes("leak2"), false);
  assert.equal(r.html.includes("circle"), false);
  assert.match(r.html, /tail/);
});

test("raw html attribute entities decoded before url check", () => {
  const r = renderMarkdown('<a href="&#106;avascript:alert(1)">x</a>');
  assert.equal(r.html.toLowerCase().includes("javascript"), false);
  assert.equal(r.dropped_urls >= 1, true);
});

test("unclosed comments and declarations removed", () => {
  const r1 = renderMarkdown("text <!-- never closed");
  assert.equal(r1.html.includes("<!--"), false);
  const r2 = renderMarkdown("a <![CDATA[ raw ]> b");
  assert.equal(r2.html.includes("CDATA"), false);
});

test("all four image data types accepted, others rejected", () => {
  for (const t of ["png", "jpeg", "gif", "webp"]) {
    const r = renderMarkdown("![a](data:image/" + t + ";base64,QUJDRA==)");
    assert.match(r.html, new RegExp("data:image/" + t));
  }
  const bad = renderMarkdown("![a](data:image/bmp;base64,QUJDRA==)");
  assert.equal(bad.html.includes("data:"), false);
});

test("fence survives backtick info string edge", () => {
  // a backtick fence whose info string contains a backtick is not a fence
  const r = renderMarkdown("``` ` ```\ncode\n```");
  assert.ok(r.html);
});

/* ------------------------------ ESM audit ------------------------------ */

test("detects unauthorized external import", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "app.mjs"), "import 'bad-cdn';\n");
    fs.writeFileSync(path.join(d, "importmap.json"), JSON.stringify({
      imports: { "bad-cdn": "https://untrusted.test/a.js" },
      allowedOrigins: ["https://ok.test"],
    }));
    const r = auditEsm(d);
    assert.equal(r.ok, true);
    assert.equal(r.unauthorized_externals.length, 1);
    assert.deepEqual(r.unauthorized_externals[0], {
      from: "app.mjs",
      spec: "bad-cdn",
      resolved: "https://untrusted.test/a.js",
    });
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("pseudo imports in comments and strings are ignored", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "a.mjs"), [
      '// import "fake1.mjs";',
      '/* import "fake2.mjs" */',
      'const s = "import \'fake3.mjs\'";',
      "const t = `import 'fake4.mjs'`;",
      'const re = /import "fake5.mjs"/;',
      'if (x) /import "fake6.mjs"/.test(y);',
      'const div = a / b / c;',
      'import "./real.mjs";',
      'const x = 1 / 2; // divide',
    ].join("\n"));
    fs.writeFileSync(path.join(d, "real.mjs"), "export const z = 1;\n");
    const r = auditEsm(d);
    const specs = r.unauthorized_externals.map((e) => e.spec);
    for (const f of ["fake1.mjs", "fake2.mjs", "fake3.mjs", "fake4.mjs",
                     "fake5.mjs", "fake6.mjs"]) {
      assert.equal(specs.includes(f), false);
    }
    assert.equal(r.files_scanned, 2);
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("importmap scopes override imports with longest prefix rule", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.mkdirSync(path.join(d, "util"));
    fs.mkdirSync(path.join(d, "util", "deep"));
    // all three import the same bare specifier "pkg/y" (prefix-mapped only)
    fs.writeFileSync(path.join(d, "root.mjs"), 'import "pkg/y";\n');
    fs.writeFileSync(path.join(d, "util", "a.mjs"), 'import "pkg/y";\n');
    fs.writeFileSync(path.join(d, "util", "deep", "b.mjs"), 'import "pkg/y";\n');
    fs.writeFileSync(path.join(d, "importmap.json"), JSON.stringify({
      imports: { "pkg/": "https://cdn.evil.test/pkg/" },
      scopes: {
        "/util/": { "pkg/": "https://ok.test/util-pkg/" },
        "/util/deep/": { "pkg/": "https://ok.test/deep-pkg/" },
      },
      allowedOrigins: ["https://ok.test"],
    }));
    const r = auditEsm(d);
    // root has no applicable scope -> falls back to evil prefix -> reported
    // util/a matches /util/ scope; util/deep/b matches the longer /util/deep/
    assert.equal(r.unauthorized_externals.length, 1);
    assert.deepEqual(r.unauthorized_externals[0], {
      from: "root.mjs",
      spec: "pkg/y",
      resolved: "https://cdn.evil.test/pkg/y",
    });
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("importmap exact key wins over longest slash prefix", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "root.mjs"),
      'import "pkg/y";\nimport "pkg/z";\n');
    fs.writeFileSync(path.join(d, "importmap.json"), JSON.stringify({
      imports: {
        "pkg/": "https://cdn.evil.test/pkg/",
        "pkg/y": "https://ok.test/y.js",
      },
      allowedOrigins: ["https://ok.test"],
    }));
    const r = auditEsm(d);
    // pkg/y exact -> ok.test allowed; pkg/z prefix -> evil origin blocked
    assert.equal(r.unauthorized_externals.length, 1);
    assert.deepEqual(r.unauthorized_externals[0], {
      from: "root.mjs",
      spec: "pkg/z",
      resolved: "https://cdn.evil.test/pkg/z",
    });
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("dynamic import and cross-file cycles detected", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "a.mjs"),
      'import "./b.mjs";\nconst p = import("./c.mjs");\n');
    fs.writeFileSync(path.join(d, "b.mjs"), 'import "./a.mjs";\n');
    fs.writeFileSync(path.join(d, "c.mjs"), 'import "./a.mjs";\n');
    const r = auditEsm(d);
    assert.ok(r.cycles.includes("a.mjs -> b.mjs"));
    assert.ok(r.cycles.includes("a.mjs -> c.mjs"));
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("self cycle canonicalized", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "loop.mjs"), 'import "./loop.mjs";\n');
    const r = auditEsm(d);
    assert.deepEqual(r.cycles, ["loop.mjs -> loop.mjs"]);
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("env allowlist leaks flagged", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    fs.writeFileSync(path.join(d, "x.js"), "");
    fs.writeFileSync(path.join(d, "env-allowlist.json"), JSON.stringify({
      exposed: {
        PUBLIC_FOO: "1",
        VITE_BAR: "2",
        SECRET_BAZ: "3",
        INTERNAL_QUX: "4",
      },
    }));
    const r = auditEsm(d);
    assert.deepEqual(r.env_leaks, ["INTERNAL_QUX", "SECRET_BAZ"]);
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("source map external and inline secrets reverse located via VLQ", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "mdg-t-"));
  try {
    const sourceContent = [
      "function auth() {",
      '  const key = "AKIAIOSFODNN7EXAMPLE";',
      '  const live = "sk_live_abcdefghijklmnop";',
      '  const pk = "PRIVATE_KEY_abcdefgh1234";',
      '  DB_PASSWORD = "supersecret123";',
      "}",
    ].join("\n");
    const mappings = [
      "AAAA", "AACA", "AACA", "AACA", "AACA", "AACA",
    ].join(";");
    const map = JSON.stringify({
      version: 3,
      sources: ["auth.src.js"],
      sourcesContent: [sourceContent],
      mappings,
    });
    fs.writeFileSync(path.join(d, "bundle.js"),
      "var a=1;\n//# sourceMappingURL=bundle.js.map\n");
    fs.writeFileSync(path.join(d, "bundle.js.map"), map);

    const inlineMap = Buffer.from(JSON.stringify({
      version: 3,
      sources: ["inline.src.js"],
      sourcesContent: ['const x = "AKIAABCDEFGHIJKLMNOP";\n'],
      mappings: "AAAA",
    })).toString("base64");
    fs.writeFileSync(path.join(d, "inline.js"),
      "var b=2;\n//# sourceMappingURL=data:application/json;base64," +
      inlineMap + "\n");

    const r = auditEsm(d);
    const f = r.secret_findings;
    assert.ok(f.length >= 5, "found " + f.length);
    const akia = f.find((x) => x.snippet.startsWith("AKIA"));
    assert.ok(akia);
    assert.equal(akia.bundle, "bundle.js");
    assert.equal(akia.source, "auth.src.js");
    assert.equal(akia.orig_line, 2);
    assert.equal(akia.gen_line >= 1, true);
    assert.match(akia.snippet, /^AKIA[0-9A-Z]{16}$/);
    const inline = f.find((x) => x.bundle === "inline.js");
    assert.ok(inline);
    assert.equal(inline.orig_line, 1);
    assert.equal(inline.gen_line, 1);
    assert.equal(f.find((x) => x.snippet.startsWith("DB_PASSWORD")).snippet,
      'DB_PASSWORD = "supersecret123"');
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});

test("benchmark stays within time and memory budgets", () => {
  const r = runBench();
  assert.equal(r.ok, true);
  assert.ok(r.seconds <= 0.45, "seconds " + r.seconds);
  assert.ok(r.max_rss <= 180 * 1024 * 1024, "rss " + r.max_rss);
  assert.ok(r.secrets >= 4, "secret findings " + r.secrets);
  assert.ok(r.cycles >= 1);
  assert.ok(r.externals >= 1);
});

