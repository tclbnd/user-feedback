import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "dompurix.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

function clean(html) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-spec-"));
  const p = path.join(dir, "doc.html");
  fs.writeFileSync(p, html);
  const d = runCli(["clean", p]);
  fs.rmSync(dir, { recursive: true, force: true });
  return d;
}

function audit(build) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-specv-"));
  build(dir);
  const d = runCli(["viteaudit", dir]);
  fs.rmSync(dir, { recursive: true, force: true });
  return d;
}

function vlq(values) {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  return values.map((v) => {
    let n = v < 0 ? -v * 2 + 1 : v * 2;
    let out = "";
    do {
      let digit = n & 31;
      n = Math.floor(n / 32);
      if (n > 0) digit |= 32;
      out += alphabet[digit];
    } while (n > 0);
    return out;
  }).join("");
}

test("clobber: reserved id and global name are stripped", () => {
  const d = clean('<div id="location"></div><a name="cookie"></a><p id="ok-one"></p>');
  assert.equal(d.blocked_clobber, 2);
  assert.ok(!d.html.includes("location"));
  assert.ok(!d.html.includes("cookie"));
  assert.ok(d.html.includes('id="ok-one"'));
});

test("clobber: duplicate id keeps first occurrence only", () => {
  const d = clean('<span id="dup"></span><span id="dup"></span><span id="dup"></span>');
  assert.equal((d.html.match(/id="dup"/g) || []).length, 1);
  assert.equal(d.blocked_clobber, 2);
});

test("clobber: form native name inside form is stripped", () => {
  const d = clean('<form action="/ok" method="post"><input name="action" id="a1"><input name="user_name" id="a2"></form>');
  assert.ok(d.blocked_clobber >= 1);
  assert.ok(!/<input[^>]*name="action"/.test(d.html));
  assert.ok(d.html.includes('name="user_name"'));
});

test("clobber: name clobber outside form is preserved", () => {
  const d = clean('<div name="length"></div>');
  assert.equal(d.blocked_clobber, 0);
  assert.ok(d.html.includes('name="length"'));
});

test("clobber: entity-encoded reserved identifier decoded before check", () => {
  const d = clean('<div id="&#108;ocation"></div>');
  assert.equal(d.blocked_clobber, 1);
  assert.ok(!/id=/.test(d.html));
});

test("xss: dangerous containers dropped wholesale", () => {
  const d = clean('<div>ok</div><script>bad()</script><style>b{}</style><svg><script>x</script></svg><math><mtext>y</mtext></math><template><p>z</p></template>');
  assert.equal(d.blocked_xss, 5);
  assert.ok(d.html.includes("<div>ok</div>"));
  assert.ok(!d.html.includes("bad"));
  assert.ok(!d.html.includes("mtext"));
});

test("xss: event handlers, style, srcdoc removed", () => {
  const d = clean('<a href="/x" onclick="evil()" style="color:red">a</a><img src="/i.png" srcdoc="<b>" alt="z">');
  assert.equal(d.blocked_xss, 3);
  assert.ok(d.html.includes('href="/x"'));
  assert.ok(d.html.includes('alt="z"'));
  assert.ok(!d.html.includes("onclick"));
  assert.ok(!d.html.includes("style="));
});

test("xss: comments and processing instructions stripped", () => {
  const d = clean('<p>a</p><!-- hi --><?xml version="1.0"?><p>b</p>');
  assert.equal(d.blocked_xss, 2);
});

test("xss: input type whitelist", () => {
  const d = clean('<input id="f1" type="file"><input id="f2" type="image"><input id="f3" type="email">');
  assert.equal(d.blocked_xss, 2);
  assert.ok(!d.html.includes("file"));
  assert.ok(d.html.includes('type="email"'));
});

test("xss: form method whitelist", () => {
  const d = clean('<form action="/x" method="dialog"></form><form action="/y" method="get"></form>');
  assert.equal(d.blocked_xss, 1);
  assert.ok(d.html.includes('method="get"'));
});

test("xss: url encoded javascript is rejected", () => {
  const d = clean('<a href="&#106;&#97;vascript:alert(1)">a</a><a href="/safe">b</a><a href="//evil.com">c</a><a href="mailto:a@b.c">d</a>');
  assert.ok(d.html.includes('href="/safe"'));
  assert.ok(d.html.includes('mailto:a@b.c'));
  assert.ok(!d.html.includes("evil"));
  assert.ok(!d.html.includes("javascript"));
});

test("xss: duplicate url attrs, any dangerous drops whole attr", () => {
  const d = clean('<a href="/safe" href="javascript:alert(1)">a</a>');
  assert.ok(!d.html.includes("href"));
  assert.ok(!d.html.includes("javascript"));
});

test("xss: control chars inside scheme rejected", () => {
  const d = clean('<a href="java\tscript:alert(1)">a</a>');
  assert.ok(!d.html.includes("javascript"));
});

test("xss: dangerous attribute survives only under xss count once", () => {
  const d = clean('<p style="x" onmouseover="y" onclick="z">t</p>');
  assert.equal(d.blocked_clobber, 0);
  assert.equal(d.blocked_xss, 3);
});

test("xss: unknown tags do not emit markup", () => {
  const d = clean('<custom data-x="1"><p>inside</p></custom>');
  assert.ok(!d.html.includes("<custom"));
  assert.ok(d.html.includes("inside"));
});

test("viteaudit: orphan assets detected recursively", () => {
  const d = audit((dir) => {
    fs.mkdirSync(path.join(dir, "assets/sub"), { recursive: true });
    fs.writeFileSync(path.join(dir, "assets/main.js"), "x");
    fs.writeFileSync(path.join(dir, "assets/sub/stray.css"), "y");
    fs.mkdirSync(path.join(dir, "other"), { recursive: true });
    fs.writeFileSync(path.join(dir, "other/unregistered.js"), "z");
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ "src/main.ts": { file: "assets/main.js" } }));
  });
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.orphan_assets, ["assets/sub/stray.css"]);
});

test("viteaudit: missing file and missing key refs", () => {
  const d = audit((dir) => {
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(dir, "assets/a.js"), "x");
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      "k1": { file: "assets/a.js", imports: ["nope"], css: ["assets/missing.css"] },
    }));
  });
  const reasons = d.broken_refs.map((r) => r.reason).sort();
  assert.deepEqual(reasons, ["missing_file", "missing_key"]);
});

test("viteaudit: integrity mismatch and weak entry SRI", () => {
  const d = audit((dir) => {
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(dir, "assets/a.js"), "hello");
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      "k1": { file: "assets/a.js", isEntry: true, integrity: "sha384-AAAAAAAA" },
      "k2": { file: "assets/a.js", isEntry: true, integrity: "sha256-" + crypto.createHash("sha256").update("hello").digest("base64") },
      "k3": { file: "assets/a.js", isEntry: true, integrity: "sha384-" + crypto.createHash("sha384").update("hello").digest("base64") },
    }));
  });
  const pairs = d.sri_failures.map((s) => `${s.entry}:${s.reason}`).sort();
  assert.deepEqual(pairs, ["k1:mismatch", "k2:weak_or_missing_sri"]);
});

test("viteaudit: import cycles canonicalised", () => {
  const d = audit((dir) => {
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      "z": { file: "z.js", imports: ["a"] },
      "a": { file: "a.js", imports: ["b"] },
      "b": { file: "b.js", imports: ["a"] },
      "c": { file: "c.js", imports: ["c"] },
    }));
  });
  assert.deepEqual(d.import_cycles, [["a", "b", "a"], ["c", "c"]]);
});

test("viteaudit: secrets in inline source map reverse-mapped", () => {
  const source = "const x = 'AKIA1234567890ABCDEF';\n";
  const map = { version: 3, sources: ["src/s.ts"], sourcesContent: [source], names: [], mappings: vlq([0, 0, 0, 0]) };
  const url = "data:application/json;base64," + Buffer.from(JSON.stringify(map)).toString("base64");
  const d = audit((dir) => {
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(dir, "assets/s.js"), `const a=1;\n//# sourceMappingURL=${url}\n`);
    fs.writeFileSync(path.join(dir, "manifest.json"), "{}");
  });
  assert.equal(d.secret_findings.length, 1);
  const f = d.secret_findings[0];
  assert.equal(f.kind, "aws_key");
  assert.equal(f.gen_file, "assets/s.js");
  // `const x = '` is 11 chars before the key -> column 12 on generated line 1.
  assert.equal(f.gen_line, 1);
  assert.equal(f.gen_col, 12);
});

test("viteaudit: secrets in external index map sections", () => {
  const source = "\nconst t = 'ghp_abcdefghijklmnopqrstuvwxyz0123456789';\n";
  const inner = { version: 3, sources: ["src/t.ts"], sourcesContent: [source], names: [], mappings: ";" + vlq([0, 0, 1, 0]) };
  const outer = { version: 3, sections: [{ offset: { line: 2, column: 0 }, map: inner }] };
  const d = audit((dir) => {
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(dir, "assets/t.js"), "a;\nb;\n\n//# sourceMappingURL=t.js.map\n");
    fs.writeFileSync(path.join(dir, "assets/t.js.map"), JSON.stringify(outer));
    fs.writeFileSync(path.join(dir, "manifest.json"), "{}");
  });
  assert.equal(d.secret_findings.length, 1);
  const f = d.secret_findings[0];
  assert.equal(f.kind, "github_token");
  // Section offset line 2 + inner mapping line 1 => generated line 4 (1-based).
  assert.equal(f.gen_line, 4);
  assert.equal(f.gen_col, 12);
});

test("xss: foreign namespace nesting does not leak handlers", () => {
  const d = clean(
    '<svg><foreignObject><p onclick="x">a</p></foreignObject></svg>' +
    '<math><annotation-xml encoding="text/html"><img src="/i" onerror="y"></annotation-xml></math>' +
    '<noscript><p title="t">n</p></noscript>' +
    '<div class="ok">after</div>'
  );
  assert.ok(!d.html.includes("onclick"));
  assert.ok(!d.html.includes("onerror"));
  assert.ok(!d.html.includes("annotation"));
  assert.ok(!d.html.includes("foreignObject"));
  assert.ok(d.html.includes('<div class="ok">after</div>'));
});

test("xss: noscript markup mutation content dropped", () => {
  const d = clean('<noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript><b>tail</b>');
  assert.ok(!d.html.includes("onerror"));
  assert.ok(d.html.includes("<b>tail</b>"));
});

test("xss: duplicate style and handler attr both removed", () => {
  const d = clean('<div style="a" STYLE="b" OnClick="c" class="x">t</div>');
  assert.ok(!d.html.includes("style"));
  assert.ok(!d.html.includes("OnClick"));
  assert.ok(d.html.includes('class="x"'));
});

test("clobber: same id via different attribute spellings collapses", () => {
  const d = clean('<div ID="a1"></div><div id="a1"></div>');
  assert.equal((d.html.match(/id="a1"/g) || []).length, 1);
  assert.equal(d.blocked_clobber, 1);
});

test("viteaudit: import cycles rotation uses smallest key", () => {
  const d = audit((dir) => {
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      "m": { file: "m.js", imports: ["p"] },
      "p": { file: "p.js", imports: ["r"] },
      "r": { file: "r.js", imports: ["m"] },
    }));
  });
  assert.deepEqual(d.import_cycles, [["m", "p", "r", "m"]]);
});

test("viteaudit: dynamicImports missing key only, present key ignored", () => {
  const d = audit((dir) => {
    fs.writeFileSync(path.join(dir, "a.js"), "x");
    fs.writeFileSync(path.join(dir, "b.js"), "y");
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      "a": { file: "a.js", dynamicImports: ["b", "ghost"] },
      "b": { file: "b.js" },
    }));
  });
  assert.deepEqual(d.broken_refs, [{ entry: "a", ref: "ghost", reason: "missing_key" }]);
});

test("viteaudit: unknown-tag closed bracket does not swallow following markup", () => {
  const d = clean('<custom><p>in</p></custom><div id="a1">after</div>');
  assert.ok(d.html.includes("after"));
  assert.ok(d.html.includes('id="a1"'));
});

test("bench completes within budget", () => {
  const d = runCli(["bench"]);
  assert.ok(d.seconds <= 0.45, `seconds ${d.seconds}`);
  assert.ok(d.max_rss <= 180 * 1024 * 1024, `rss ${d.max_rss}`);
});
