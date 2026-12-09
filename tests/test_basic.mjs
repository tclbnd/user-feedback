import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "xmlguard.mjs");

function runCli(args) {
  const out = execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" });
  return JSON.parse(out);
}

test("basic rss sanitize preserves safe markup", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "xmlg-basic-"));
  const feed = path.join(dir, "feed.xml");
  fs.writeFileSync(
    feed,
    `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Release 1.0 &amp; Notes</title>
    <link>https://example.com/posts/1</link>
    <description><![CDATA[<p>Read <strong>more</strong> at <a href="https://example.com/docs">docs</a>.</p>]]></description>
  </item>
</channel></rss>`
  );
  const res = runCli(["sanitize", feed]);
  assert.equal(res.ok, true);
  assert.equal(res.items.length, 1);
  assert.equal(res.items[0].title, "Release 1.0 &amp; Notes");
  assert.equal(res.items[0].link, "https://example.com/posts/1");
  assert.ok(res.items[0].content_html.includes("<strong>more</strong>"));
  assert.ok(res.items[0].content_html.includes('href="https://example.com/docs"'));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic bundleaudit detects direct duplicate module", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "xmlg-stats-"));
  fs.writeFileSync(
    path.join(dir, "webpack-stats.json"),
    JSON.stringify({
      mode: "development",
      devtool: "eval",
      chunks: [
        { name: "app.js", imports: [], modules: [{ name: "src/util.js", size: 500 }] },
        { name: "admin.js", imports: [], modules: [{ name: "src/util.js", size: 500 }] },
      ],
    })
  );
  const res = runCli(["bundleaudit", dir]);
  assert.equal(res.ok, true);
  assert.equal(res.duplicate_modules.length, 1);
  assert.equal(res.duplicate_modules[0].module, "src/util.js");
  assert.equal(res.duplicate_modules[0].wasted_bytes, 500);
  fs.rmSync(dir, { recursive: true, force: true });
});
