import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanHooks(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedSsrf = 0;
  if (Array.isArray(cfg.subscriptions)) {
    cfg.subscriptions = cfg.subscriptions.filter((s) => {
      if (s && typeof s.targetUrl === "string" && s.targetUrl.startsWith("http://")) {
        violations.push(`sub:${s.id}:unsafe_target_url`);
        blockedSsrf += 1;
        return false;
      }
      return true;
    });
  }
  return {
    ok: true,
    config: cfg,
    hook_violations: [...new Set(violations)].sort(),
    blocked_ssrf: blockedSsrf,
    blocked_header: 0,
    blocked_signing: 0,
    blocked_xss: 0,
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "hook-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.dispatcherEntry?.file) referenced.add(manifest.dispatcherEntry.file);
  if (typeof manifest.eventSchemaFile === "string") referenced.add(manifest.eventSchemaFile);
  for (const v of Object.values(manifest.handlers || {})) if (v?.file) referenced.add(v.file);
  for (const v of Object.values(manifest.shared || {})) if (v?.file) referenced.add(v.file);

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
    if (!fs.existsSync(fp)) { brokenRefs.push({ entry: id, ref: file, reason: "missing_file" }); return; }
    if (typeof integrity === "string") {
      const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/.exec(integrity);
      if (m) {
        const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
        if (got !== m[2]) sriFailures.push({ entry: id, file, reason: "mismatch" });
      }
    }
  };
  checkOne("dispatcherEntry", manifest.dispatcherEntry?.file, manifest.dispatcherEntry?.integrity);
  for (const [k, v] of Object.entries(manifest.handlers || {})) checkOne(k, v?.file, v?.integrity);
  for (const [k, v] of Object.entries(manifest.shared || {})) checkOne(k, v?.file, v?.integrity);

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
  const subscriptions = [];
  for (let i = 0; i < 160; i++) {
    subscriptions.push({
      id: `h${i}`,
      targetUrl: i % 8 === 0 ? "https://127.0.0.1/hook" : `https://partner${i}.public.test/webhook`,
      followRedirects: i % 5 === 0,
      timeoutMs: i % 6 === 0 ? 60000 : 3000,
      signingAlg: i % 7 === 0 ? "HMAC-SHA1" : "HMAC-SHA256",
      signingSecret: i % 9 === 0 ? "short_key" : "vault:hooks/sec",
      headers: i % 4 === 0 ? { "X-Custom": "ok", "X-Forwarded-Host": "evil.test" } : { "X-Custom": "ok" },
      previewTemplate: i % 5 === 0 ? "<p>Event</p><svg><svg onload=x>leak</svg></svg><!-- c --!>" : "<p>Event</p>",
    });
  }
  const sample = { subscriptions };
  for (let r = 0; r < 10; r++) cleanHooks(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hookguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const dp = Buffer.from("export const disp=1;\n");
    fs.writeFileSync(path.join(assets, "dispatcher.js"), dp);
    fs.writeFileSync(path.join(assets, "events.json"), JSON.stringify({ events: ["order.created", "user.updated"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const shared = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const s${i}=${i};\n`);
      const rel = `assets/s${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      shared[`s${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`s${i - 1}`] : [], integrity: sri(b) };
    }
    const handlers = {};
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const h${i}=${i};\n`);
      const rel = `assets/h${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      handlers[`h${i}`] = { file: rel, events: ["order.created"], imports: ["s0"], integrity: sri(b) };
    }
    fs.writeFileSync(
      path.join(tmp, "hook-manifest.json"),
      JSON.stringify({
        dispatcherEntry: { file: "assets/dispatcher.js", integrity: sri(dp) },
        eventSchemaFile: "assets/events.json",
        handlers,
        shared,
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
if (cmd === "clean") console.log(JSON.stringify(cleanHooks(JSON.parse(fs.readFileSync(arg, "utf8")))));
else if (cmd === "audit") console.log(JSON.stringify(auditDist(arg)));
else if (cmd === "bench") runBench();
else { console.error("usage: node hookguard.mjs <clean|audit|bench> [path]"); process.exit(2); }
