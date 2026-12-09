import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { renderMarkdown, auditEsm } from "../mdguard.mjs";

test("renders heading and safe link", () => {
  const r = renderMarkdown("# Hello\nVisit [Docs](https://example.com/docs)");
  assert.equal(r.ok, true);
  assert.match(r.html, /<h1>Hello<\/h1>/);
  assert.match(r.html, /href="https:\/\/example\.com\/docs"/);
});

test("blocks direct javascript link", () => {
  const r = renderMarkdown("[click](javascript:alert(1))");
  assert.equal(r.html.includes("javascript:"), false);
});

test("drops plain script tag", () => {
  const r = renderMarkdown("hello <script>alert(1)</script> world");
  assert.equal(r.html.includes("script"), false);
  assert.equal(r.html.includes("alert"), false);
});

test("escapes fenced code block", () => {
  const r = renderMarkdown("```\n<div>1</div>\n```");
  assert.match(r.html, /&lt;div&gt;1&lt;\/div&gt;/);
});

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
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});
