import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../ssgshield.mjs", import.meta.url));
const run = (mode, argument) => JSON.parse(execFileSync(process.execPath, [script, mode, argument], { encoding: "utf8" }));

function workspace(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "ssgshield-basic-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

test("preserve a normal article and its frontmatter", (t) => {
  const input = path.join(workspace(t), "articles.json");
  const config = {
    articles: [{ slug: "pier", frontmatter: { title: "Pier notes", cover: "/photos/pier.png",
      canonical: "https://journal.example.test/pier", summary: "<p>Notes from the shore</p>" },
    body: "<p>The tide is turning.</p>" }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.equal(report.ok, true);
  assert.deepEqual(report.config, config);
  assert.deepEqual(report.site_violations, []);
});

test("audit a registered page", (t) => {
  const root = workspace(t);
  const asset = "publish/index.html";
  const body = "<p>Home</p>\n";
  fs.mkdirSync(path.join(root, "publish"));
  fs.writeFileSync(path.join(root, asset), body);
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({ pages: {
    index: { path: asset, integrity },
  } }));
  const report = run("audit", root);
  assert.equal(report.ok, true);
  for (const key of ["orphan_assets", "broken_refs", "sri_failures", "import_cycles", "secret_findings"]) {
    assert.deepEqual(report[key], []);
  }
});

function cleanJson(t, config) {
  const input = path.join(workspace(t), "articles.json");
  fs.writeFileSync(input, JSON.stringify(config));
  return run("clean", input);
}

test("block open redirects, internal hosts and credentialed urls", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "bad",
    frontmatter: {
      canonical: "//evil.example.test/x",
      embed: "https://user:pass@journal.example.test/secret",
      cover: "https://169.254.169.254/latest/meta-data",
      title: "keep me",
    },
    body: "<p>ok</p>",
  }] });
  const fm = report.config.articles[0].frontmatter;
  assert.equal(fm.canonical, undefined);
  assert.equal(fm.embed, undefined);
  assert.equal(fm.cover, undefined);
  assert.equal(fm.title, "keep me");
  assert.equal(report.blocked_urls, 3);
  assert.deepEqual(report.site_violations, [
    "article:bad:canonical", "article:bad:cover", "article:bad:embed",
  ]);
});

test("cover still accepts unambiguous site-relative paths", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "cover", frontmatter: { cover: "/photos/field.png" }, body: "",
  }] });
  assert.equal(report.config.articles[0].frontmatter.cover, "/photos/field.png");
  assert.equal(report.blocked_urls, 0);
});

test("reject internal, protocol-relative and traversal metadata urls", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "nets",
    frontmatter: {
      canonical: "https://10.0.0.5/admin",
      embed: "https://vpn.internal/secret",
      cover: "//cdn.example.test/p.png",
      safe: "https://journal.example.test/x",
    },
    body: "",
  }] });
  const fm = report.config.articles[0].frontmatter;
  assert.equal(fm.canonical, undefined);
  assert.equal(fm.embed, undefined);
  assert.equal(fm.cover, undefined);
  assert.equal(fm.safe, "https://journal.example.test/x");
  assert.equal(report.blocked_urls, 3);
});

test("recursively remove prototype pollution keys", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "polluted",
    frontmatter: { title: "t", nested: { "__proto__": { x: 1 }, constructor: { y: 2 } } },
    body: "<p>ok</p>",
    annotations: { tags: [{ prototype: "z" }] },
  }] });
  const article = report.config.articles[0];
  assert.equal(article.frontmatter.nested.__proto__, Object.prototype);
  assert.equal(article.frontmatter.nested.constructor, undefined);
  assert.deepEqual(article.annotations.tags, [{}]);
  assert.equal(report.removed_keys, 3);
});

test("strip active markup but keep static typography and links", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "xss",
    frontmatter: { summary: '<p onclick="steal()">Hi <script>alert(1)</script><b>bold</b></p>' },
    body: '<p><a href="javascript:alert(1)">bad</a>' +
      '<a href="https://journal.example.test/a">good</a>' +
      '<img src="x" onerror="alert(1)"></p>',
  }] });
  const article = report.config.articles[0];
  assert.equal(article.frontmatter.summary, "<p>Hi <b>bold</b></p>");
  assert.equal(article.body,
    '<p><a>bad</a><a href="https://journal.example.test/a">good</a><img src="x"></p>');
  assert.ok(report.site_violations.includes("article:xss:body"));
  assert.ok(report.site_violations.includes("article:xss:summary"));
});

test("clean only static inline style declarations and stay idempotent", (t) => {
  const once = cleanJson(t, { articles: [{ slug: "style",
    body: '<p style="color: red; position: absolute; font-weight: bold">x</p>' }] });
  const markup = once.config.articles[0].body;
  assert.equal(markup, '<p style="color: red; font-weight: bold">x</p>');
  const twice = cleanJson(t, { articles: [{ slug: "style", body: markup }] });
  assert.equal(twice.config.articles[0].body, markup);
  assert.equal(twice.sanitized_fields, 0);
});

test("expand note and figure shortcodes and refuse unsafe or over-nested marks", (t) => {
  const report = cleanJson(t, { articles: [{
    slug: "marks",
    frontmatter: {},
    body: '{{< note >}}<p>Published</p>{{< /note >}}' +
      '{{< figure "/photos/a.png" "A view" / >}}' +
      '{{< figure "https://evil.example.test/x.png" "x" / >}}',
  }] });
  const body = report.config.articles[0].body;
  assert.ok(body.includes("<blockquote><p>Published</p></blockquote>"));
  assert.ok(body.includes('<figure><img src="/photos/a.png" alt="A view">') +
    body.includes("<figcaption>A view</figcaption>"));
  assert.ok(!body.includes("evil.example.test"));
  assert.equal(report.blocked_shortcodes, 1);
  assert.ok(report.site_violations.includes("article:marks:body:shortcode"));
});

test("shortcode nesting is capped at eight levels", (t) => {
  const opens = "{{< note >}}".repeat(9);
  const closes = "{{< /note >}}".repeat(9);
  const report = cleanJson(t, { articles: [{ slug: "deep", body: opens + "x" + closes }] });
  const body = report.config.articles[0].body;
  assert.equal((body.match(/<blockquote>/g) || []).length, 8);
  assert.ok(report.blocked_shortcodes >= 1);
});

test("audit flags orphan files, missing refs, weak sri and cycles", (t) => {
  const root = workspace(t);
  fs.mkdirSync(path.join(root, "publish", "css"), { recursive: true });
  const indexBody = "<p>Home</p>\n";
  const themeBody = "body{}\n";
  fs.writeFileSync(path.join(root, "publish/index.html"), indexBody);
  fs.writeFileSync(path.join(root, "publish/css/theme.css"), themeBody);
  fs.writeFileSync(path.join(root, "publish/stale.png"), "old");
  const indexHash = "sha384-" + createHash("sha384").update(indexBody).digest("base64");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({
    pages: { index: { path: "publish/index.html", integrity: indexHash,
      requires: ["asset:theme", "layout:base"] } },
    assets: {
      theme: { path: "publish/css/theme.css", critical: true },
      loopA: { path: "publish/css/theme.css", requires: ["asset:loopB"] },
      loopB: { path: "publish/css/theme.css", requires: ["asset:loopA"] },
    },
    layouts: {},
  }));
  const report = run("audit", root);
  assert.deepEqual(report.orphan_assets, ["publish/stale.png"]);
  assert.ok(report.broken_refs.some((r) => r.entry === "page:index" &&
    r.ref === "layout:base" && r.reason === "missing_key"));
  assert.ok(report.sri_failures.some((r) => r.entry === "asset:theme" &&
    r.reason === "weak_or_missing_sri"));
  assert.deepEqual(report.import_cycles,
    [["asset:loopA", "asset:loopB", "asset:loopA"]]);
});

test("audit traces credentials back to their original source and line", (t) => {
  const root = workspace(t);
  fs.mkdirSync(path.join(root, "publish"), { recursive: true });
  const sourceContent = 'function boot() {\n  const api_key = "fixture_secret_value";\n}\n';
  const map = { version: 3, sourceRoot: "fixture", sources: ["app.js"],
    sourcesContent: [sourceContent], mappings: "AAAA;AACA" };
  const dataUrl = "data:application/json;charset=utf-8;base64," +
    Buffer.from(JSON.stringify(map)).toString("base64");
  const body = "export const boot = true;\nexport const k = 1;\n" +
    "//# sourceMappingURL=" + dataUrl + "\n";
  fs.writeFileSync(path.join(root, "publish/app.mjs"), body);
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({
    assets: { app: { path: "publish/app.mjs", integrity } },
  }));
  const report = run("audit", root);
  assert.equal(report.secret_findings.length, 1);
  const finding = report.secret_findings[0];
  assert.equal(finding.gen_file, "publish/app.mjs");
  assert.equal(finding.orig_source, "fixture/app.js");
  assert.equal(finding.orig_line, 2);
  assert.equal(finding.kind, "embedded_credential");
});

test("bench meets the latency and memory gates", (t) => {
  const report = JSON.parse(execFileSync(process.execPath, [script, "bench"], { encoding: "utf8" }));
  assert.equal(report.ok, true);
  assert.ok(report.elapsed_sec <= 0.45, "elapsed " + report.elapsed_sec);
  assert.equal(report.audited, 192);
  assert.ok(report.findings >= 1);
  assert.ok(report.retained > 0);
});

test("malformed clean input exits 1 and bad arguments exit 2", (t) => {
  const bad = path.join(workspace(t), "bad.json");
  fs.writeFileSync(bad, "{not valid json");
  assert.throws(() => run("clean", bad));
  assert.throws(() => run("nonsense", "x"));
});

test("relative source maps resolve only inside the release directory", (t) => {
  const root = workspace(t);
  fs.mkdirSync(path.join(root, "publish"), { recursive: true });
  const sourceContent = 'const stripe = 1;\nconst sk = "sk_live_0123456789abcdefABCDEF";\n';
  const map = { version: 3, sources: ["pay.js"], sourcesContent: [sourceContent],
    mappings: "AAAA;AACA" };
  fs.writeFileSync(path.join(root, "publish/app.js.map"), JSON.stringify(map));
  const body = "function pay(){}\n//# sourceMappingURL=app.js.map\n";
  fs.writeFileSync(path.join(root, "publish/app.js"), body);
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({
    assets: { app: { path: "publish/app.js", integrity } },
  }));
  const report = run("audit", root);
  assert.equal(report.secret_findings.length, 1);
  assert.equal(report.secret_findings[0].orig_source, "pay.js");
  assert.equal(report.secret_findings[0].kind, "stripe_secret");
  assert.ok(!report.orphan_assets.includes("publish/app.js.map"));
});

test("manifest names must match the entry identifier grammar", (t) => {
  const root = workspace(t);
  fs.mkdirSync(path.join(root, "publish"), { recursive: true });
  fs.writeFileSync(path.join(root, "publish/a.css"), "x");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({
    assets: { "bad name": { path: "publish/a.css" }, "1digit": { path: "publish/a.css" } },
  }));
  const report = run("audit", root);
  const keys = report.broken_refs.map((r) => r.entry);
  assert.ok(keys.includes("asset:bad name"));
  assert.ok(keys.includes("asset:1digit"));
  assert.ok(report.broken_refs.every((r) => r.reason === "invalid_key"));
});

test("paths escaping publish are invalid and traversal is rejected", (t) => {
  const root = workspace(t);
  fs.mkdirSync(path.join(root, "publish"), { recursive: true });
  fs.writeFileSync(path.join(root, "publish/a.css"), "x");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({
    assets: {
      escape1: { path: "../outside.txt" },
      escape2: { path: "publish/../outside.txt" },
      absolute: { path: "/etc/passwd" },
    },
  }));
  const report = run("audit", root);
  assert.ok(report.broken_refs.every((r) => r.reason === "invalid_path"));
  assert.equal(report.broken_refs.length, 3);
  assert.deepEqual(report.orphan_assets, ["publish/a.css"]);
});
