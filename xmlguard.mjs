#!/usr/bin/env node
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function decodeBasicEntities(s) {
  return s
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&amp;/g, "&");
}

function escapeText(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function expandInlineEntities(xml) {
  const defs = new Map();
  const re = /<!ENTITY\s+([A-Za-z0-9_.-]+)\s+"([^"]*)"\s*>/g;
  let m;
  while ((m = re.exec(xml)) !== null) {
    defs.set(m[1], m[2]);
  }
  let out = xml;
  for (let round = 0; round < 3; round++) {
    for (const [k, v] of defs) {
      out = out.split(`&${k};`).join(v);
    }
  }
  return out;
}

function naiveHtmlClean(html) {
  let out = html.replace(/<script[\s\S]*?<\/script>/gi, "");
  // Slow linear-like attribute scan with redundant substring rebuilds
  let res = "";
  let i = 0;
  while (i < out.length) {
    const lt = out.indexOf("<", i);
    if (lt === -1) {
      res += out.slice(i);
      break;
    }
    res += out.slice(i, lt);
    const gt = out.indexOf(">", lt + 1);
    if (gt === -1) {
      res += out.slice(lt);
      break;
    }
    const tag = out.slice(lt, gt + 1);
    let cleaned = tag;
    for (let k = 0; k < cleaned.length; k++) {
      if (cleaned.slice(k, k + 11).toLowerCase() === "javascript:") {
        cleaned = cleaned.slice(0, k) + cleaned.slice(k + 11);
      }
    }
    res += cleaned;
    i = gt + 1;
  }
  return res;
}

function extractTagText(block, name) {
  const re = new RegExp(`<${name}[^>]*>([\\s\\S]*?)<\\/${name}>`, "i");
  const m = re.exec(block);
  if (!m) return "";
  let val = m[1].trim();
  const cdata = /^<!\[CDATA\[([\s\S]*?)\]\]>$/.exec(val);
  if (cdata) return cdata[1];
  return decodeBasicEntities(val);
}

function sanitizeXml(raw) {
  const expanded = expandInlineEntities(raw);
  const items = [];
  const itemRe = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
  let m;
  while ((m = itemRe.exec(expanded)) !== null) {
    const body = m[1];
    const title = escapeText(extractTagText(body, "title"));
    const link = extractTagText(body, "link");
    const desc = extractTagText(body, "description");
    items.push({
      title,
      link,
      content_html: naiveHtmlClean(desc),
    });
  }
  return {
    ok: true,
    items,
    blocked_xxe: 0,
    blocked_xss: 0,
  };
}

function auditBundle(distDir) {
  const statsPath = path.join(distDir, "webpack-stats.json");
  const duplicate_modules = [];
  const config_leaks = [];
  const secret_findings = [];
  if (fs.existsSync(statsPath)) {
    const stats = JSON.parse(fs.readFileSync(statsPath, "utf8"));
    const seen = [];
    for (const ch of stats.chunks || []) {
      for (const mod of ch.modules || []) {
        let entry = null;
        for (let i = 0; i < seen.length; i++) {
          if (seen[i].name === mod.name) {
            entry = seen[i];
            break;
          }
        }
        if (!entry) {
          entry = { name: mod.name, size: mod.size || 0, chunks: [] };
          seen.push(entry);
        }
        if (!entry.chunks.includes(ch.name)) entry.chunks.push(ch.name);
      }
    }
    for (const e of seen) {
      if (e.chunks.length >= 2) {
        e.chunks.sort();
        duplicate_modules.push({
          module: e.name,
          chunks: e.chunks,
          wasted_bytes: (e.chunks.length - 1) * e.size,
        });
      }
    }
    duplicate_modules.sort((a, b) => a.module.localeCompare(b.module));
  }
  return {
    ok: true,
    duplicate_modules,
    chunk_cycles: [],
    config_leaks,
    secret_findings,
  };
}

function runBench() {
  const t0 = performance.now();
  const parts = ['<?xml version="1.0"?><rss version="2.0"><channel>'];
  const longText = "alpha beta gamma ".repeat(18);
  for (let i = 0; i < 600; i++) {
    parts.push(
      `<item><title>Post ${i}</title><link>https://site.test/p/${i}</link><description><![CDATA[<p data-x="${longText}">${longText}<a href="https://site.test/${i}" title="ok">link</a></p>]]></description></item>`
    );
  }
  parts.push("</channel></rss>");
  const xml = parts.join("\n");
  let sanitized = 0;
  for (let r = 0; r < 4; r++) {
    const out = sanitizeXml(xml);
    sanitized += out.items.length;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "xmlg-bench-"));
  const chunks = [];
  for (let c = 0; c < 30; c++) {
    const mods = [];
    for (let j = 0; j < 700; j++) {
      mods.push({ name: `babel-loader!./src/mod_${(j + c * 37) % 3000}.js?v=1`, size: 420 + (j % 50) });
    }
    chunks.push({ name: `chunk_${c}.js`, imports: [`chunk_${(c + 1) % 4}.js`], modules: mods });
  }
  fs.writeFileSync(
    path.join(tmpDir, "webpack-stats.json"),
    JSON.stringify({ mode: "production", devtool: "source-map", chunks })
  );
  let audit = null;
  for (let r = 0; r < 6; r++) audit = auditBundle(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    items: sanitized,
    dups: audit.duplicate_modules.length,
    cycles: audit.chunk_cycles.length,
    leaks: audit.config_leaks.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

const [, , cmd, ...rest] = process.argv;
if (cmd === "sanitize" && rest[0]) {
  const raw = fs.readFileSync(rest[0], "utf8");
  console.log(JSON.stringify(sanitizeXml(raw)));
} else if (cmd === "bundleaudit" && rest[0]) {
  console.log(JSON.stringify(auditBundle(rest[0])));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: xmlguard.mjs <sanitize|bundleaudit|bench> [arg]");
  process.exit(2);
}
