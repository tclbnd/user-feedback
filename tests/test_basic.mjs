import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("pdfshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe report template", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t1-"));
  try {
    const fp = path.join(tmp, "tpl.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        metadata: { title: "Q4 Financial Summary", author: "Finance", custom: { department: "HQ" } },
        styles: ['.h1{color:#111;background:url("/static/logo.png");}'],
        html: '<section><h1>Report</h1><img src="/static/chart.png"></section>',
        assets: [{ id: "logo", url: "/static/logo.png", kind: "image" }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_action, 0);
    assert.equal(res.blocked_xss, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid report dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ren = Buffer.from("export const r=1;\n");
    const tpl = Buffer.from("<html><body>ok</body></html>");
    fs.writeFileSync(path.join(assets, "renderer.js"), ren);
    fs.writeFileSync(path.join(assets, "invoice.html"), tpl);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "report-manifest.json"),
      JSON.stringify({
        rendererEntry: { file: "assets/renderer.js", integrity: sri(ren) },
        templates: { invoice: { file: "assets/invoice.html", partials: [], fonts: [], integrity: sri(tpl) } },
        partials: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
    assert.deepEqual(res.import_cycles, []);
    assert.deepEqual(res.secret_findings, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("clean blocks pdf actions, ssrf and xss end to end", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t3-"));
  try {
    const fp = path.join(tmp, "tpl.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        metadata: {
          title: "Q4 /JavaScript (app.alert(1))",
          author: "Ops",
          openAction: "/JavaScript (app.alert(1))",
          js: "",
          custom: {
            "/Launch": "cmd.exe",
            note: "see /OpenAction",
            deep: { "/URI": "x", keep: "1" },
          },
        },
        styles: [
          '@import url("http://169.254.169.254/x.css"); .a{color:red}',
          '.b{width:expression(alert(1));background:url("file:///etc/passwd")}',
          '.c{background:url("/static/ok.png")}',
        ],
        html: '<div><script>alert(1)</script><p onclick="x()">hi</p><img src="javascript:alert(1)"><img src="http://10.0.0.1/x.png"><img src="/static/ok.png"><!-- leak --><svg><a>z</a></svg></div>',
        assets: [
          { id: "logo", url: "/static/logo.png", kind: "image" },
          { id: "evil", url: "file:///etc/shadow", kind: "file" },
        ],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_action, 5);
    assert.equal(res.blocked_ssrf, 4);
    assert.equal(res.blocked_xss, 6);
    assert.deepEqual(res.pdf_violations, [
      "asset:evil",
      "html:ssrf_tag",
      "meta.custom:/Launch",
      "meta.custom:deep./URI",
      "meta.custom:note",
      "meta:openAction",
      "meta:title:sanitized",
      "style[0]:ssrf",
      "style[1]:css_exec",
      "style[1]:ssrf",
    ]);
    const t = res.template;
    assert.equal(t.metadata.openAction, undefined);
    assert.equal(t.metadata.js, "");
    assert.equal(t.metadata.title, "Q4  (app.alert(1))");
    assert.equal(t.metadata.custom["/Launch"], undefined);
    assert.equal(t.metadata.custom.note, undefined);
    assert.equal(t.metadata.custom.deep["/URI"], undefined);
    assert.equal(t.metadata.custom.deep.keep, "1");
    assert.equal(t.assets.length, 1);
    assert.equal(t.assets[0].id, "logo");
    assert.equal(t.styles[0], " .a{color:red}");
    assert.equal(t.styles[1], ".b{background:none}");
    assert.equal(t.styles[2], '.c{background:url("/static/ok.png")}');
    assert.equal(t.html, '<div>hi</p><img src="/static/ok.png"></div>');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("clean decodes entity obfuscated protocols", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t4-"));
  try {
    const fp = path.join(tmp, "tpl.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        metadata: {},
        styles: [],
        html: '<img src="javas&#99;ript:alert(1)"><a href="https://example.com/x">l</a><img src="/ok.png">',
        assets: [],
      }),
    );
    const res = runCli(["clean", fp]);
    // entity-encoded javascript: img (xss) + <a> with https:// (dangerous //) stripped
    assert.equal(res.blocked_xss, 2);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.template.html, 'l</a><img src="/ok.png">');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit detects orphans, broken refs, sri failures, cycles and secrets", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t5-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(path.join(assets, "sub"), { recursive: true });
    const sri384 = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const sri256 = (b) => "sha256-" + crypto.createHash("sha256").update(b).digest("base64");
    const w = (rel, content) => fs.writeFileSync(path.join(tmp, rel), content);

    const ren = Buffer.from("export const r=1;\n");
    const tweak = Buffer.from("<html>weak</html>");
    const tbad = Buffer.from("<html>bad</html>");
    const p1 = Buffer.from("<div>p1</div>");
    const p2 = Buffer.from("<div>p2</div>");
    const p3 = Buffer.from("<div>p3</div>");
    w("assets/renderer.js", ren);
    w("assets/tweak.html", tweak);
    w("assets/tbad.html", tbad);
    w("assets/p1.html", p1);
    w("assets/p2.html", p2);
    w("assets/p3.html", p3);
    w("assets/orphan.js", "export const o=1;\n");
    w("assets/sub/deep.css", ".x{}\n");

    // minified bundles carrying leaked credentials + sourcemaps
    const bundle = 'const k="AKIAIOSFODNN7EXAMPLE";\n';
    const bundleMap = Buffer.from(
      JSON.stringify({ version: 3, sources: ["src/orig.ts"], mappings: "AAAA" }),
    ).toString("base64");
    w("assets/bundle.js", bundle + "//# sourceMappingURL=data:application/json;base64," + bundleMap + "\n");
    const ext = 'var t="sk_live_4eC39HqLyjWDarjtT1zdp7dc";\n';
    w("assets/ext.js", ext + "//# sourceMappingURL=ext.js.map?v=2#hash\n");
    w(
      "assets/ext.js.map",
      JSON.stringify({ version: 3, sourceRoot: "src", sources: ["keys.ts"], mappings: "AAAA" }),
    );

    const manifest = {
      rendererEntry: { file: "assets/renderer.js", integrity: sri384(ren) },
      templates: {
        t_missing: { file: "assets/nope.html", partials: ["ghost"], fonts: [] },
        t_weak: { file: "assets/tweak.html", partials: [], fonts: [], integrity: sri256(tweak) },
        t_bad: { file: "assets/tbad.html", partials: [], fonts: [], integrity: "sha384-" + Buffer.alloc(48, 7).toString("base64") },
      },
      partials: {
        p1: { file: "assets/p1.html", isCritical: true, imports: ["p2"], integrity: sri384(p1) },
        p2: { file: "assets/p2.html", isCritical: false, imports: ["p1"] },
        p3: { file: "assets/p3.html", isCritical: true, imports: [], integrity: "md5-zzzz" },
      },
    };
    w("report-manifest.json", JSON.stringify(manifest));

    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, ["assets/bundle.js", "assets/ext.js", "assets/orphan.js", "assets/sub/deep.css"]);
    assert.deepEqual(res.broken_refs, [
      { entry: "t_missing", ref: "assets/nope.html", reason: "missing_file" },
      { entry: "t_missing", ref: "ghost", reason: "missing_key" },
    ]);
    assert.deepEqual(res.sri_failures, [
      { entry: "p3", file: "assets/p3.html", reason: "weak_or_missing_sri" },
      { entry: "t_bad", file: "assets/tbad.html", reason: "mismatch" },
      { entry: "t_missing", file: "assets/nope.html", reason: "weak_or_missing_sri" },
      { entry: "t_weak", file: "assets/tweak.html", reason: "weak_or_missing_sri" },
    ]);
    assert.deepEqual(res.import_cycles, [["p1", "p2", "p1"]]);
    assert.deepEqual(res.secret_findings, [
      {
        kind: "aws_key",
        gen_file: "assets/bundle.js",
        gen_line: 1,
        gen_col: bundle.indexOf("AKIA") + 1,
        orig_source: "src/orig.ts",
        orig_line: 1,
      },
      {
        kind: "stripe_key",
        gen_file: "assets/ext.js",
        gen_line: 1,
        gen_col: ext.indexOf("sk_live") + 1,
        orig_source: "src/keys.ts",
        orig_line: 1,
      },
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("bench meets latency and memory budget", () => {
  const res = runCli(["bench"]);
  assert.equal(res.ok, true);
  assert.ok(res.elapsed_sec <= 0.45, `bench too slow: ${res.elapsed_sec}s`);
  assert.ok(res.peak_rss_mib <= 180, `bench rss too high: ${res.peak_rss_mib} MiB`);
});
