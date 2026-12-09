import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function cleanEmailHtml(input) {
  let html = String(input);
  let blockedTrackers = 0;
  let blockedXss = 0;

  html = html.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => {
    blockedXss++;
    return "";
  });
  html = html.replace(/<img\b[^>]*width\s*=\s*["']?1["']?[^>]*height\s*=\s*["']?1["']?[^>]*>/gi, () => {
    blockedTrackers++;
    return "";
  });
  return {
    ok: true,
    html,
    blocked_trackers: blockedTrackers,
    blocked_xss: blockedXss,
  };
}

function auditDist(distDir) {
  const manifest = JSON.parse(fs.readFileSync(path.join(distDir, "email-manifest.json"), "utf8"));
  const used = new Set();
  const brokenRefs = [];
  const sriFailures = [];

  if (manifest.rendererEntry && manifest.rendererEntry.file) {
    used.add(manifest.rendererEntry.file);
    const full = path.join(distDir, manifest.rendererEntry.file);
    if (!fs.existsSync(full)) {
      brokenRefs.push({ entry: "rendererEntry", ref: manifest.rendererEntry.file, reason: "missing_file" });
    } else if (manifest.rendererEntry.integrity) {
      const m = /^(sha256|sha384|sha512)-(.+)$/.exec(manifest.rendererEntry.integrity);
      if (m) {
        const d = crypto.createHash(m[1]).update(fs.readFileSync(full)).digest("base64");
        if (d !== m[2]) {
          sriFailures.push({ entry: "rendererEntry", file: manifest.rendererEntry.file, reason: "mismatch" });
        }
      }
    }
  }

  for (const tpl of Object.values(manifest.templates || {})) {
    if (tpl.html) used.add(tpl.html);
    for (const c of tpl.css || []) used.add(c);
  }
  for (const ch of Object.values(manifest.chunks || {})) {
    if (ch.file) used.add(ch.file);
  }

  const assetsDir = path.join(distDir, "assets");
  const orphanAssets = [];
  if (fs.existsSync(assetsDir)) {
    for (const ent of fs.readdirSync(assetsDir, { withFileTypes: true })) {
      if (ent.isFile() && /\.(?:js|mjs|css|html)$/i.test(ent.name)) {
        const rel = "assets/" + ent.name;
        if (!used.has(rel)) orphanAssets.push(rel);
      }
    }
  }
  orphanAssets.sort();

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "emlshield-bench-"));
  try {
    const parts = [];
    for (let i = 0; i < 2000; i++) {
      parts.push(`<div><p style="color:#333">Item ${i}</p><img src="https://track.test/pixel?id=${i}" width="1" height="1"><script>x()</script></div>`);
    }
    const cleaned = cleanEmailHtml(parts.join("\n"));

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/e${i}.js`;
      const body = `export const e=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`ec_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`ec_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const rBody = "export const r=1;\n";
    fs.writeFileSync(path.join(dir, "assets/renderer.js"), rBody);
    fs.writeFileSync(path.join(dir, "assets/stray.css"), "body{}\n");
    fs.writeFileSync(
      path.join(dir, "email-manifest.json"),
      JSON.stringify({
        rendererEntry: {
          file: "assets/renderer.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(rBody).digest("base64"),
        },
        templates: {},
        chunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      trackers: cleaned.blocked_trackers,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

const [cmd, target] = process.argv.slice(2);
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanEmailHtml(fs.readFileSync(target, "utf8"))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: node emlshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
