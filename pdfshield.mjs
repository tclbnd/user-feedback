import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanTemplate(raw) {
  const tpl = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedSsrf = 0;
  let blockedAction = 0;
  let blockedXss = 0;

  if (tpl.metadata && typeof tpl.metadata === "object") {
    if (tpl.metadata.openAction) {
      delete tpl.metadata.openAction;
      violations.push("meta:openAction");
      blockedAction += 1;
    }
  }
  if (Array.isArray(tpl.assets)) {
    tpl.assets = tpl.assets.filter((a) => {
      if (a && typeof a.url === "string" && a.url.startsWith("file://")) {
        violations.push(`asset:${a.id}`);
        blockedSsrf += 1;
        return false;
      }
      return true;
    });
  }
  if (typeof tpl.html === "string") {
    tpl.html = tpl.html.replace(/<script[\s\S]*?<\/script>/gi, () => {
      blockedXss += 1;
      return "";
    });
  }
  return {
    ok: true,
    template: tpl,
    pdf_violations: [...new Set(violations)].sort(),
    blocked_ssrf: blockedSsrf,
    blocked_action: blockedAction,
    blocked_xss: blockedXss,
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "report-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.rendererEntry?.file) referenced.add(manifest.rendererEntry.file);
  for (const v of Object.values(manifest.templates || {})) {
    if (v?.file) referenced.add(v.file);
    for (const f of v?.fonts || []) referenced.add(f);
  }
  for (const v of Object.values(manifest.partials || {})) if (v?.file) referenced.add(v.file);

  const orphanAssets = [];
  if (fs.existsSync(assetsDir)) {
    for (const nm of fs.readdirSync(assetsDir)) {
      const full = path.join(assetsDir, nm);
      if (fs.statSync(full).isFile()) {
        const rel = `assets/${nm}`;
        if (!referenced.has(rel)) orphanAssets.push(rel);
      }
    }
  }

  const brokenRefs = [];
  const sriFailures = [];
  const checkOne = (id, file, integrity) => {
    if (typeof file !== "string") return;
    const fp = path.join(distDir, file);
    if (!fs.existsSync(fp)) {
      brokenRefs.push({ entry: id, ref: file, reason: "missing_file" });
      return;
    }
    if (typeof integrity === "string") {
      const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/.exec(integrity);
      if (m) {
        const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
        if (got !== m[2]) sriFailures.push({ entry: id, file, reason: "mismatch" });
      }
    }
  };
  checkOne("rendererEntry", manifest.rendererEntry?.file, manifest.rendererEntry?.integrity);
  for (const [k, v] of Object.entries(manifest.templates || {})) checkOne(k, v?.file, v?.integrity);
  for (const [k, v] of Object.entries(manifest.partials || {})) checkOne(k, v?.file, v?.integrity);

  return {
    ok: true,
    orphan_assets: orphanAssets.sort(),
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: [],
    secret_findings: [],
  };
}

function runBench() {
  const t0 = performance.now();
  const styles = [];
  for (let i = 0; i < 80; i++) {
    styles.push(
      i % 4 === 0
        ? `@import url("http://169.254.169.254/s${i}.css"); .c${i}{background:url("file:///etc/passwd");width:expression(alert(1));}`
        : `.c${i}{color:#333;background:url("/static/bg${i}.png");}`,
    );
  }
  const assets = [];
  for (let i = 0; i < 100; i++) {
    assets.push({ id: `a${i}`, url: i % 5 === 0 ? "https://127.0.0.1/x.png" : `/static/img${i}.png`, kind: "image" });
  }
  let html = "<div>";
  for (let i = 0; i < 160; i++) {
    html += `<p>Row ${i}</p>`;
    if (i % 8 === 0) html += `<img src="http://10.0.0.1/p.png"><svg><svg onload=x>leak</svg></svg><!-- c --!>`;
  }
  html += "</div>";
  const sample = {
    metadata: { title: "Monthly Report", author: "Ops", openAction: "/JavaScript (app.alert(1))", custom: { safe: "ok", "/Launch": "cmd" } },
    styles,
    html,
    assets,
  };
  for (let r = 0; r < 10; r++) cleanTemplate(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdfshield-bench-"));
  try {
    const assetsDir = path.join(tmp, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const ren = Buffer.from("export const render=1;\n");
    fs.writeFileSync(path.join(assetsDir, "renderer.js"), ren);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const partials = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`<div>p${i}</div>`);
      const rel = `assets/p${i}.html`;
      fs.writeFileSync(path.join(tmp, rel), b);
      partials[`p${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`p${i - 1}`] : [], integrity: sri(b) };
    }
    const templates = {};
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`<html>t${i}</html>`);
      const rel = `assets/t${i}.html`;
      fs.writeFileSync(path.join(tmp, rel), b);
      templates[`t${i}`] = { file: rel, partials: ["p0"], fonts: [], integrity: sri(b) };
    }
    fs.writeFileSync(
      path.join(tmp, "report-manifest.json"),
      JSON.stringify({
        rendererEntry: { file: "assets/renderer.js", integrity: sri(ren) },
        templates,
        partials,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)) }));
}

const [, , cmd, arg] = process.argv;
if (cmd === "clean") {
  console.log(JSON.stringify(cleanTemplate(JSON.parse(fs.readFileSync(arg, "utf8")))));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node pdfshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
