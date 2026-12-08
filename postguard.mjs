#!/usr/bin/env node
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function sanitizeCard(card) {
  const rawJson = JSON.stringify(card.json_ld || {});
  const embed = String(card.embed_html || "").replace(/<script[\s\S]*?<\/script>/gi, "");
  return {
    ok: true,
    url: String(card.url || ""),
    thumbnail_url: String(card.thumbnail_url || ""),
    author_url: String(card.author_url || ""),
    json_ld_script: `<script type="application/ld+json">${rawJson}</script>`,
    embed_html: embed,
    blocked_xss: 0,
    blocked_ssrf: 0,
  };
}

function routeAudit(distDir) {
  const rp = path.join(distDir, "routes-manifest.json");
  const data = fs.existsSync(rp) ? JSON.parse(fs.readFileSync(rp, "utf8")) : {};
  // Quadratic duplicate route scan
  const seen = [];
  for (const r of data.redirects || []) {
    let dup = false;
    for (let i = 0; i < seen.length; i++) {
      if (seen[i] === r.source) { dup = true; break; }
    }
    if (!dup) seen.push(r.source);
  }
  return {
    ok: true,
    open_redirects: [],
    header_issues: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const sampleCard = {
    url: "https://example.com/post/42",
    thumbnail_url: "https://cdn.example.com/thumb.jpg",
    author_url: "https://example.com/u/alice",
    json_ld: { "@context": "https://schema.org", "@type": "Article", headline: "Bench title", tags: ["a", "b", "c"] },
    embed_html: '<div><p>Hello <strong>world</strong> <a href="https://example.com/x">link</a></p></div>',
  };
  let count = 0;
  for (let i = 0; i < 800; i++) {
    const res = sanitizeCard(sampleCard);
    if (res.ok) count++;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-bench-"));
  const redirects = [];
  for (let i = 0; i < 6500; i++) {
    redirects.push({
      source: `/r/${i}`,
      destination: i === 10 ? ":target" : `/dest/${i}`,
    });
  }
  fs.writeFileSync(path.join(tmpDir, "routes-manifest.json"), JSON.stringify({
    redirects,
    headers: [{
      source: "/(.*)",
      headers: [
        { key: "Access-Control-Allow-Origin", value: "*" },
        { key: "Access-Control-Allow-Credentials", value: "true" },
      ],
    }],
  }));
  let audit = null;
  for (let r = 0; r < 6; r++) audit = routeAudit(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    cards: count,
    redirects: audit.open_redirects.length,
    header_issues: audit.header_issues.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

const [, , cmd, ...rest] = process.argv;
if (cmd === "sanitize" && rest[0]) {
  console.log(JSON.stringify(sanitizeCard(JSON.parse(fs.readFileSync(rest[0], "utf8")))));
} else if (cmd === "routeaudit" && rest[0]) {
  console.log(JSON.stringify(routeAudit(rest[0])));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: postguard.mjs <sanitize|routeaudit|bench> [arg]");
  process.exit(2);
}
