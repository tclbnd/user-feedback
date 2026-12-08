import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { renderTemplate, auditMetafile } from "../tplguard.mjs";

test("renders simple interpolation and escapes html", () => {
  const r = renderTemplate("<p>Hello {{user.name}}</p>", { user: { name: "<b>Alice</b>" } });
  assert.equal(r.ok, true);
  assert.equal(r.html, "<p>Hello &lt;b&gt;Alice&lt;/b&gt;</p>");
});

test("renders conditional block", () => {
  const r = renderTemplate("<div>{{#if show}}<span>yes</span>{{/if}}</div>", { show: true });
  assert.equal(r.html, "<div><span>yes</span></div>");
});

test("renders each loop", () => {
  const r = renderTemplate("<ul>{{#each items}}<li>{{title}}</li>{{/each}}</ul>", { items: [{ title: "A" }, { title: "B" }] });
  assert.equal(r.html, "<ul><li>A</li><li>B</li></ul>");
});

test("keeps safe href attribute", () => {
  const r = renderTemplate('<a href="{{url}}">go</a>', { url: "https://example.com/ok" });
  assert.match(r.html, /href="https:\/\/example\.com\/ok"/);
});

test("detects server module leak in metafile", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "tplg-t-"));
  try {
    fs.writeFileSync(path.join(d, "metafile.json"), JSON.stringify({
      inputs: { "src/app.ts": { imports: [{ path: "src/server/secret.ts" }] }, "src/server/secret.ts": { imports: [] } },
      outputs: { "app.js": { bytes: 1000, entryPoint: "src/app.ts", imports: [], inputs: { "src/server/secret.ts": { bytesInOutput: 100 } } } },
    }));
    const r = auditMetafile(d);
    assert.equal(r.forbidden_leaks.length, 1);
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});
