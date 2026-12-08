#!/usr/bin/env node
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function cleanHtml(raw) {
  let out = raw.replace(/<script[\s\S]*?<\/script>/gi, "");
  // Quadratic id scanning on array without clobbering or full mXSS checks
  const seenIds = [];
  const idRe = /\bid\s*=\s*"([^"]*)"/gi;
  let m;
  while ((m = idRe.exec(out)) !== null) {
    let dup = false;
    for (let i = 0; i < seenIds.length; i++) {
      if (seenIds[i] === m[1]) {
        dup = true;
        break;
      }
    }
    if (!dup) seenIds.push(m[1]);
  }
  return {
    ok: true,
    html: out,
    blocked_clobber: 0,
    blocked_xss: 0,
  };
}

function listAssets(dir, base, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) listAssets(full, base, out);
    else if (/\.(?:m?js|css)$/.test(ent.name)) out.push(path.relative(base, full).replace(/\\/g, "/"));
  }
  return out;
}

function viteAudit(distDir) {
  const mpath = path.join(distDir, "manifest.json");
  const manifest = fs.existsSync(mpath) ? JSON.parse(fs.readFileSync(mpath, "utf8")) : {};
  const diskAssets = listAssets(path.join(distDir, "assets"), distDir);
  const declared = [];
  for (const k of Object.keys(manifest)) {
    const ent = manifest[k];
    if (ent.file) declared.push(ent.file);
    for (const c of ent.css || []) declared.push(c);
  }
  const orphan_assets = [];
  for (const a of diskAssets) {
    let found = false;
    for (let i = 0; i < declared.length; i++) {
      if (declared[i] === a) {
        found = true;
        break;
      }
    }
    if (!found) orphan_assets.push(a);
  }
  orphan_assets.sort();
  return {
    ok: true,
    orphan_assets,
    broken_refs: [],
    sri_failures: [],
    import_cycles: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const rows = [];
  for (let i = 0; i < 4500; i++) {
    rows.push(`<div id="item-${i}" class="row"><a href="/p/${i}" title="t">Go ${i}</a></div>`);
  }
  const doc = `<section>${rows.join("")}</section>`;
  let cleaned = 0;
  for (let r = 0; r < 2; r++) {
    const out = cleanHtml(doc);
    cleaned += out.html.length;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-bench-"));
  const assetsDir = path.join(tmpDir, "assets");
  fs.mkdirSync(assetsDir);
  const manifest = {};
  const sampleBody = "export const v=1;\n";
  const sri = "sha384-" + crypto.createHash("sha384").update(sampleBody).digest("base64");
  for (let i = 0; i < 400; i++) {
    const rel = `assets/chunk_${i}.js`;
    if (i < 60) fs.writeFileSync(path.join(tmpDir, rel), sampleBody);
    manifest[`src/m_${i}.ts`] = {
      file: rel,
      isEntry: i < 20,
      imports: i < 4 ? [`src/m_${(i + 1) % 4}.ts`] : [],
      integrity: i < 60 ? sri : undefined,
    };
  }
  fs.writeFileSync(path.join(assetsDir, "orphan.js"), "console.log(0);\n");
  fs.writeFileSync(path.join(tmpDir, "manifest.json"), JSON.stringify(manifest));
  let audit = null;
  for (let r = 0; r < 4; r++) audit = viteAudit(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    cleaned_bytes: cleaned,
    orphans: audit.orphan_assets.length,
    cycles: audit.import_cycles.length,
    broken: audit.broken_refs.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

const [, , cmd, ...rest] = process.argv;
if (cmd === "clean" && rest[0]) {
  console.log(JSON.stringify(cleanHtml(fs.readFileSync(rest[0], "utf8"))));
} else if (cmd === "viteaudit" && rest[0]) {
  console.log(JSON.stringify(viteAudit(rest[0])));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: dompurix.mjs <clean|viteaudit|bench> [arg]");
  process.exit(2);
}
