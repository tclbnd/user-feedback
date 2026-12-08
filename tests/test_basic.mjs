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

test("basic clean preserves safe form markup", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-b1-"));
  const p = path.join(dir, "doc.html");
  fs.writeFileSync(p, '<form action="/submit" method="post"><label for="email-box">Email</label><input id="email-box" name="user_email" type="email"></form>');
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.ok(d.html.includes('action="/submit"'));
  assert.ok(d.html.includes('id="email-box"'));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic viteaudit passes clean manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "console.log(1);\n";
  fs.writeFileSync(path.join(dir, "assets/main.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "manifest.json"),
    JSON.stringify({ "src/main.ts": { file: "assets/main.js", isEntry: true, imports: [], integrity: sri } })
  );
  const d = runCli(["viteaudit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});

function clean(html) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-s-"));
  const p = path.join(dir, "doc.html");
  fs.writeFileSync(p, html);
  const d = runCli(["clean", p]);
  fs.rmSync(dir, { recursive: true, force: true });
  return d;
}

test("clobbering: reserved global identifiers on id and name are stripped", () => {
  const d = clean('<div id="document"></div><span name="location"></span><img id="GetElementById">');
  assert.ok(!d.html.includes("document"));
  assert.ok(!d.html.includes("location"));
  assert.equal(d.blocked_clobber, 3);
});

test("clobbering: form-native names are blocked inside forms but allowed on form itself", () => {
  const d = clean('<form name="action" action="/x" method="post"><input name="submit" type="submit"><button name="reset" type="button"></button></form>');
  assert.ok(d.html.includes('name="action"'));
  assert.ok(!/name="submit"/.test(d.html));
  assert.ok(!/name="reset"/.test(d.html));
  assert.ok(d.blocked_clobber >= 2);
});

test("clobbering: entity-encoded reserved names are decoded before checks", () => {
  const d = clean('<div id="&quot;onclick=1"></div><a id="jav&#x09;ascript"></a>');
  assert.ok(!d.html.includes("id="));
  assert.equal(d.blocked_clobber, 2);
});

test("clobbering: duplicate ids keep first only and count each repeat", () => {
  const d = clean('<p id="dup">a</p><p id="dup">b</p><p id="dup">c</p>');
  assert.equal((d.html.match(/id="dup"/g) || []).length, 1);
  assert.equal(d.blocked_clobber, 2);
});

test("mXSS: dangerous containers (script/style/iframe/svg/math/noscript/template) removed wholesale", () => {
  const d = clean(
    '<div>ok</div><script>alert(1)</script>' +
    '<style>body{}</style><iframe src="x"></iframe>' +
    '<svg><script>alert(2)</script></svg>' +
    '<math><mi>x</mi></math>' +
    '<noscript><img src=x onerror=alert(3)></noscript>' +
    '<template><b>nope</b></template>'
  );
  for (const bad of ["<script", "<style", "<iframe", "<svg", "<math", "<noscript", "<template", "alert", "onerror"]) {
    assert.ok(!d.html.includes(bad), "should not contain " + bad);
  }
  assert.ok(d.html.includes("<div>ok</div>"));
  assert.ok(d.blocked_xss >= 7);
});

test("mXSS: namespace mutation nesting drops inner payloads", () => {
  const d = clean('<svg><p><style><a id="</style><img src=x onerror=alert(1)>"></a></style></p></svg><p>safe</p>');
  assert.ok(!d.html.includes("onerror"));
  assert.ok(!d.html.includes("<svg"));
  assert.ok(d.html.includes("<p>safe</p>"));
});

test("mXSS: event handlers, style, srcdoc and formaction are removed", () => {
  const d = clean(
    '<p onclick="evil()" style="color:red" srcdoc="x" formaction="javascript:0" background="y" autofocus ping="z">x</p>' +
    '<a xlink:href="javascript:1">y</a>'
  );
  for (const bad of ["onclick", "style", "srcdoc", "formaction", "background", "autofocus", "ping", "xlink"]) {
    assert.ok(!d.html.includes(bad), "should not contain " + bad);
  }
  assert.ok(d.blocked_xss >= 8);
});

test("mXSS: dangerous URLs including entity disguises are rejected", () => {
  const cases = [
    '<a href="javascript:alert(1)">x</a>',
    '<a href="java&#x73;cript:alert(1)">x</a>',
    '<a href="java&Tab;script:1">x</a>',
    '<a href="  JaVaScRiPt:1">x</a>',
    '<a href="//evil.com">x</a>',
    '<a href="data:text/html,1">x</a>',
    '<img src="vbscript:msgbox(1)">',
    '<img src="  https://ok.com/x">',
  ];
  const d = clean(cases.join(""));
  assert.ok(!d.html.includes('href="'));
  assert.ok(!d.html.includes("vbscript"));
  assert.ok(!d.html.includes('src="//'));
  assert.ok(!d.html.includes("data:text/html"));
  assert.ok(d.html.includes('src="https://ok.com/x"'));
  assert.equal(d.blocked_xss, 7);
});

test("mXSS: duplicate URL attribute with a dangerous value drops the attribute", () => {
  const d = clean('<a href="/safe" href="javascript:evil">x</a><img src="/a.png" src="/b.png">');
  assert.ok(!d.html.includes("href="));
  assert.ok(d.html.includes('src="/a.png"'));
});

test("mXSS: comments and processing instructions are stripped and counted", () => {
  const d = clean('<p>a</p><!-- comment --><?php echo 1 ?><p>b</p>');
  assert.ok(!d.html.includes("<!--"));
  assert.ok(!d.html.includes("<?"));
  assert.equal(d.blocked_xss, 2);
});

test("whitelist: input/button/form restricted types and methods", () => {
  const d = clean(
    '<form method="PUT" action="/go"><input type="file"><input type="text" value="v" placeholder="p">' +
    '<button type="reset">r</button><button type="submit">s</button></form>'
  );
  assert.ok(!d.html.includes("PUT"));
  assert.ok(!d.html.includes('type="file"'));
  assert.ok(!d.html.includes('type="reset"'));
  assert.ok(d.html.includes('type="text"'));
  assert.ok(d.html.includes('type="submit"'));
  assert.equal(d.blocked_xss, 3);
});

test("whitelist: label for follows id rules and class charset is enforced", () => {
  const d = clean('<label for="email-box">E</label><label for="document">D</label><div class="ok fine">a</div><div class="evil()">b</div>');
  assert.ok(d.html.includes('for="email-box"'));
  assert.ok(!d.html.includes('for="document"'));
  assert.ok(d.html.includes('class="ok fine"'));
  assert.ok(!d.html.includes("evil()"));
});

test("audit: orphan assets and broken refs are detected", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-a1-"));
  fs.mkdirSync(path.join(dir, "assets", "nested"), { recursive: true });
  fs.writeFileSync(path.join(dir, "assets", "main.js"), "1");
  fs.writeFileSync(path.join(dir, "assets", "nested", "orphan.css"), "x{}");
  fs.writeFileSync(
    path.join(dir, "manifest.json"),
    JSON.stringify({
      "src/main.ts": { file: "assets/main.js", isEntry: true, imports: ["src/missing.ts"], integrity: "sha256-AAAA" },
      "src/gone.ts": { file: "assets/gone.js" },
    })
  );
  const d = runCli(["viteaudit", dir]);
  assert.deepEqual(d.orphan_assets, ["assets/nested/orphan.css"]);
  assert.ok(d.broken_refs.some((r) => r.entry === "src/main.ts" && r.ref === "src/missing.ts" && r.reason === "missing_key"));
  assert.ok(d.broken_refs.some((r) => r.entry === "src/gone.ts" && r.ref === "assets/gone.js" && r.reason === "missing_file"));
  assert.ok(d.sri_failures.some((s) => s.entry === "src/main.ts" && s.reason === "weak_or_missing_sri"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("audit: SRI mismatch and weak algorithm flagged", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-a2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "abc";
  fs.writeFileSync(path.join(dir, "assets", "a.js"), body);
  fs.writeFileSync(path.join(dir, "assets", "b.js"), body);
  fs.writeFileSync(
    path.join(dir, "manifest.json"),
    JSON.stringify({
      "src/a.ts": { file: "assets/a.js", isEntry: true, integrity: "sha384-" + crypto.randomBytes(48).toString("base64") },
      "src/b.ts": { file: "assets/b.js", integrity: "sha256-" + crypto.createHash("sha256").update(body).digest("base64") },
    })
  );
  const d = runCli(["viteaudit", dir]);
  assert.ok(d.sri_failures.some((s) => s.entry === "src/a.ts" && s.reason === "mismatch"));
  assert.ok(d.sri_failures.some((s) => s.entry === "src/b.ts" && s.reason === "mismatch"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("audit: import cycles normalized with minimum rotation", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-a3-"));
  fs.mkdirSync(path.join(dir, "assets"));
  for (const f of ["a", "b", "c", "z"]) fs.writeFileSync(path.join(dir, "assets", f + ".js"), "");
  const manifest = {
    "src/a.ts": { file: "assets/a.js", imports: ["src/b.ts"] },
    "src/b.ts": { file: "assets/b.js", imports: ["src/c.ts"] },
    "src/c.ts": { file: "assets/c.js", imports: ["src/a.ts", "src/z.ts"] },
    "src/z.ts": { file: "assets/z.js", imports: ["src/b.ts"] },
  };
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify(manifest));
  const d = runCli(["viteaudit", dir]);
  assert.ok(d.import_cycles.includes(["src/a.ts", "src/b.ts", "src/c.ts", "src/a.ts"]));
  assert.ok(d.import_cycles.includes(["src/b.ts", "src/c.ts", "src/z.ts", "src/b.ts"]));
  fs.rmSync(dir, { recursive: true, force: true });
});

function b64vlq(values) {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const enc = (n) => {
    let x = n < 0 ? ((-n) << 1) | 1 : n << 1;
    let out = "";
    do {
      let digit = x & 31;
      x >>>= 5;
      if (x > 0) digit |= 32;
      out += chars[digit];
    } while (x > 0);
    return out;
  };
  let gc = 0;
  let si = 0;
  let ol = 0;
  let oc = 0;
  let ni = 0;
  return values.map((v) => {
    let seg = enc(v.genCol - gc); gc = v.genCol;
    seg += enc(v.src - si); si = v.src;
    seg += enc(v.origLine - ol); ol = v.origLine;
    seg += enc(v.origCol - oc); oc = v.origCol;
    seg += enc(v.name - ni); ni = v.name;
    return seg;
  }).join(",");
}

test("audit: source map secrets located with precise 1-based line/col (external and index maps)", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-a4-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const names = ["normal", "aws_key", "github_token"];
  // b64vlq encodes relative deltas; decoder keeps absolute name index across lines.
  // line 1 (zero based 0): col 10 -> name idx 1 (aws_key);
  // line 3 (idx 2): col 4 -> name delta +1 => absolute idx 2 (github_token)
  const line1 = b64vlq([{ genCol: 10, src: 0, origLine: 0, origCol: 10, name: 1 }]);
  const line3 = b64vlq([{ genCol: 4, src: 0, origLine: 2, origCol: 4, name: 1 }]);
  const map = { version: 3, names, mappings: line1 + ";;" + line3, sources: ["x.ts"] };
  fs.writeFileSync(path.join(dir, "assets", "main.js.map"), JSON.stringify(map));
  fs.writeFileSync(path.join(dir, "assets", "main.js"), "var x=1;\n//# sourceMappingURL=main.js.map\n");

  // index map (sections) with inline private_key
  const sub = {
    version: 3,
    names: ["private_key"],
    mappings: b64vlq([{ genCol: 7, src: 0, origLine: 0, origCol: 7, name: 0 }]),
    sources: ["y.ts"],
  };
  const indexMap = { version: 3, sections: [{ offset: { line: 2, column: 0 }, map: sub }] };
  const inline = "data:application/json;base64," + Buffer.from(JSON.stringify(indexMap)).toString("base64");
  fs.writeFileSync(path.join(dir, "assets", "chunk.mjs"), "a;\nb;\n//# sourceMappingURL=" + inline + "\n");

  const d = runCli(["viteaudit", dir]);
  const f = d.secret_findings;
  assert.ok(f.some((s) => s.gen_file === "assets/main.js" && s.gen_line === 1 && s.gen_col === 11 && s.kind === "aws_key"), JSON.stringify(f));
  assert.ok(f.some((s) => s.gen_file === "assets/main.js" && s.gen_line === 3 && s.gen_col === 5 && s.kind === "github_token"), JSON.stringify(f));
  assert.ok(f.some((s) => s.gen_file === "assets/chunk.mjs" && s.gen_line === 3 && s.gen_col === 8 && s.kind === "private_key"), JSON.stringify(f));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("bench stays within time and memory budgets", () => {
  const d = runCli(["bench"]);
  assert.equal(d.ok, true);
  assert.ok(d.seconds <= 0.45, "seconds=" + d.seconds);
  assert.ok(d.max_rss <= 180 * 1024 * 1024, "rss=" + d.max_rss);
  assert.ok(d.cycles >= 1);
});
