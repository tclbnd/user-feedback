import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "postguard.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic sanitize preserves safe card", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-b1-"));
  const p = path.join(dir, "card.json");
  fs.writeFileSync(p, JSON.stringify({
    url: "https://example.com/article",
    thumbnail_url: "https://cdn.example.com/pic.png",
    author_url: "https://example.com/u/1",
    json_ld: { "@context": "https://schema.org", "@type": "Article", headline: "Hello" },
    embed_html: "<p>Read <strong>now</strong></p>",
  }));
  const d = runCli(["sanitize", p]);
  assert.equal(d.ok, true);
  assert.equal(d.url, "https://example.com/article");
  assert.ok(d.json_ld_script.includes('"headline":"Hello"'));
  assert.ok(d.embed_html.includes("<strong>now</strong>"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic routeaudit passes clean manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-b2-"));
  fs.writeFileSync(path.join(dir, "routes-manifest.json"), JSON.stringify({
    redirects: [{ source: "/old", destination: "/new" }],
    headers: [{
      source: "/(.*)",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Content-Security-Policy", value: "default-src 'self'" },
      ],
    }],
  }));
  const d = runCli(["routeaudit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.open_redirects, []);
  assert.deepEqual(d.header_issues, []);
  fs.rmSync(dir, { recursive: true, force: true });
});
