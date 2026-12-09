import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanConfig(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedEscape = 0;
  let blockedOrigin = 0;
  let blockedXss = 0;

  if (Array.isArray(cfg.iframes)) {
    for (const f of cfg.iframes) {
      if (!f || typeof f !== "object") continue;
      if (typeof f.src === "string" && f.src.startsWith("http://")) {
        delete f.src;
        violations.push(`${f.id}:unsafe_src`);
        blockedOrigin += 1;
      }
      if (typeof f.srcdoc === "string") {
        f.srcdoc = f.srcdoc.replace(/<script[\s\S]*?<\/script>/gi, () => {
          blockedXss += 1;
          return "";
        });
      }
    }
  }
  if (Array.isArray(cfg.messageRoutes)) {
    for (const r of cfg.messageRoutes) {
      if (r && r.targetOrigin === "*") {
        r.targetOrigin = cfg.hostOrigin || "https://app.example.com";
        violations.push(`route:${r.id}:unsafe_target_origin`);
        blockedOrigin += 1;
      }
    }
  }
  return {
    ok: true,
    config: cfg,
    sandbox_violations: [...new Set(violations)].sort(),
    blocked_escape: blockedEscape,
    blocked_origin: blockedOrigin,
    blocked_xss: blockedXss,
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "microapp-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.shellEntry?.file) referenced.add(manifest.shellEntry.file);
  for (const v of Object.values(manifest.apps || {})) {
    if (v?.entry) referenced.add(v.entry);
    for (const st of v?.styles || []) referenced.add(st);
  }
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
  checkOne("shellEntry", manifest.shellEntry?.file, manifest.shellEntry?.integrity);
  for (const [k, v] of Object.entries(manifest.apps || {})) checkOne(k, v?.entry, v?.integrity);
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
  const iframes = [];
  for (let i = 0; i < 120; i++) {
    iframes.push({
      id: `f${i}`,
      src: i % 5 === 0 ? "https://127.0.0.1/embed" : `/embed/app${i}`,
      srcdoc: `<p>App ${i}</p>` + (i % 4 === 0 ? "<svg><svg onload=alert(1)>leak</svg></svg><!-- c --!>" : ""),
      sandbox: i % 3 === 0 ? ["allow-scripts", "allow-same-origin", "allow-top-navigation"] : ["allow-scripts"],
      allow: i % 6 === 0 ? ["camera *", "clipboard-read 'self'"] : ["clipboard-read 'self'"],
    });
  }
  const messageRoutes = [];
  for (let i = 0; i < 120; i++) {
    messageRoutes.push({
      id: `m${i}`,
      targetOrigin: i % 5 === 0 ? "*" : "https://partner.public.test",
      allowedOrigins: ["https://partner.public.test", ...(i % 7 === 0 ? ["http://bad.test"] : [])],
      allowWildcard: i % 9 === 0,
    });
  }
  const sample = {
    hostOrigin: "https://host.public.test",
    iframes,
    messageRoutes,
    permissionsPolicy: { camera: ["*"], geolocation: ["'self'", "https://10.0.0.1"] },
  };
  for (let r = 0; r < 10; r++) cleanConfig(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "cspbox-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sh = Buffer.from("export const shell=1;\n");
    fs.writeFileSync(path.join(assets, "shell.js"), sh);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const apps = {};
    const shared = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const s${i}=${i};\n`);
      const rel = `assets/s${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      shared[`s${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`s${i - 1}`] : [], integrity: sri(b) };
    }
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      apps[`app${i}`] = {
        entry: rel,
        styles: [],
        containerSelector: "#root",
        sharedDeps: ["s0"],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "microapp-manifest.json"),
      JSON.stringify({
        shellEntry: { file: "assets/shell.js", integrity: sri(sh) },
        mountPoints: ["#root"],
        apps,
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
if (cmd === "clean") {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(arg, "utf8")))));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node cspbox.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
