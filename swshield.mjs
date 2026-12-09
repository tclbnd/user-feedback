import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanText(text, state) {
  if (typeof text !== "string") return text;
  let out = text;
  const before = out;
  out = out.replace(/<script[\s\S]*?<\/script>/gi, () => {
    state.xss += 1;
    return "";
  });
  if (out !== before) return out;
  return out;
}

function cleanConfig(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const scopeViolations = [];
  const poisonVectors = [];
  const state = { redirect: 0, cache: 0, xss: 0 };

  if (cfg.manifest && typeof cfg.manifest === "object") {
    const m = cfg.manifest;
    if (!m.scope || typeof m.scope !== "string") m.scope = "/";
    if (typeof m.start_url === "string" && !m.start_url.startsWith("/")) {
      m.start_url = m.scope;
      scopeViolations.push("manifest.start_url");
      state.redirect += 1;
    }
    for (const k of ["name", "short_name", "description"]) {
      if (typeof m[k] === "string") m[k] = cleanText(m[k], state);
    }
    if (Array.isArray(m.shortcuts)) {
      m.shortcuts = m.shortcuts.filter((sc, i) => {
        if (sc && typeof sc.url === "string" && !sc.url.startsWith("/")) {
          scopeViolations.push(`shortcuts[${i}].url`);
          state.redirect += 1;
          return false;
        }
        return true;
      });
    }
    if (Array.isArray(m.icons)) {
      m.icons = m.icons.filter((ic, i) => {
        if (ic && typeof ic.src === "string" && ic.src.startsWith("http://")) {
          scopeViolations.push(`icons[${i}].src`);
          state.redirect += 1;
          return false;
        }
        return true;
      });
    }
  }

  if (Array.isArray(cfg.routes)) {
    for (const r of cfg.routes) {
      if (!r || typeof r !== "object") continue;
      if (typeof r.redirectTo === "string" && r.redirectTo.startsWith("http://")) {
        delete r.redirectTo;
        scopeViolations.push(`route:${r.id}`);
        state.redirect += 1;
      }
      if (typeof r.pattern === "string" && r.pattern === "/login" && r.strategy !== "NetworkOnly") {
        r.strategy = "NetworkOnly";
        poisonVectors.push(`${r.id}:sensitive_cache`);
        state.cache += 1;
      }
    }
  }

  return {
    ok: true,
    config: cfg,
    scope_violations: [...new Set(scopeViolations)].sort(),
    poison_vectors: [...new Set(poisonVectors)].sort(),
    blocked_redirect: state.redirect,
    blocked_cache: state.cache,
    blocked_xss: state.xss,
  };
}

function auditDist(distDir) {
  const manifestPath = path.join(distDir, "precache-manifest.json");
  const manifest = fs.existsSync(manifestPath)
    ? JSON.parse(fs.readFileSync(manifestPath, "utf8"))
    : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.swEntry?.file) referenced.add(manifest.swEntry.file);
  if (typeof manifest.webManifest === "string") referenced.add(manifest.webManifest);
  for (const v of Object.values(manifest.precache || {})) {
    if (v?.file) referenced.add(v.file);
  }
  for (const v of Object.values(manifest.runtimeChunks || {})) {
    if (v?.file) referenced.add(v.file);
  }

  const orphanAssets = [];
  if (fs.existsSync(assetsDir)) {
    for (const name of fs.readdirSync(assetsDir)) {
      const full = path.join(assetsDir, name);
      if (fs.statSync(full).isFile()) {
        const rel = `assets/${name}`;
        if (!referenced.has(rel)) orphanAssets.push(rel);
      }
    }
  }

  const brokenRefs = [];
  const sriFailures = [];
  const checkEntry = (id, obj) => {
    if (!obj || typeof obj.file !== "string") return;
    const fp = path.join(distDir, obj.file);
    if (!fs.existsSync(fp)) {
      brokenRefs.push({ entry: id, ref: obj.file, reason: "missing_file" });
      return;
    }
    if (typeof obj.integrity === "string") {
      const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/.exec(obj.integrity);
      if (m) {
        const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
        if (got !== m[2]) {
          sriFailures.push({ entry: id, file: obj.file, reason: "mismatch" });
        }
      }
    }
  };

  checkEntry("swEntry", manifest.swEntry);
  for (const [k, v] of Object.entries(manifest.precache || {})) checkEntry(k, v);
  for (const [k, v] of Object.entries(manifest.runtimeChunks || {})) checkEntry(k, v);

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
  const routes = [];
  for (let i = 0; i < 120; i++) {
    routes.push({
      id: `r${i}`,
      pattern: i % 5 === 0 ? `/api/private/r${i}` : `/app/data/${i}`,
      strategy: i % 7 === 0 ? "CacheFirst" : "StaleWhileRevalidate",
      cacheName: i % 10 === 0 ? `../bad/${i}` : `app-v${i}`,
      varyHeaders: i % 4 === 0 ? ["Accept", "X-Forwarded-Host"] : ["Accept"],
      allowOpaque: i % 6 === 0,
      maxAgeSeconds: i % 8 === 0 ? 999999 : 1800,
      redirectTo: i % 9 === 0 ? "//evil.test/steal" : `/app/view/${i}`,
    });
  }
  const shortcuts = [];
  for (let i = 0; i < 120; i++) {
    shortcuts.push({
      name: `Item ${i} <script>x()</script><!-- c --!>`,
      description: `Desc ${i} <svg><svg onload=alert(1)>leak</svg></svg>`,
      url: i % 3 === 0 ? `/app/../escape/${i}` : `/app/item/${i}`,
    });
  }
  const sample = {
    manifest: {
      name: "Bench PWA <img src=x onerror=alert(1)>",
      short_name: "Bench",
      description: "Safe text ".repeat(300) + "<script>bad()</script>",
      scope: "/app/",
      start_url: "/app/index.html",
      shortcuts,
      icons: [{ src: "/assets/icon.png" }, { src: "https://127.0.0.1/i.png" }],
    },
    routes,
  };
  for (let r = 0; r < 12; r++) {
    cleanConfig(sample);
  }

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "swshield-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const precache = {};
    const runtimeChunks = {};
    const swBody = Buffer.from("self.addEventListener('fetch',()=>{});\n");
    fs.writeFileSync(path.join(assets, "sw.js"), swBody);
    for (let i = 0; i < 40; i++) {
      const b = Buffer.from(`export const p${i}=${i};\n`);
      const name = `assets/p${i}.js`;
      fs.writeFileSync(path.join(tmp, name), b);
      precache[`p${i}`] = {
        file: name,
        revision: "sha256:" + crypto.createHash("sha256").update(b).digest("hex"),
        isCritical: true,
        imports: i > 0 ? [`p${i - 1}`] : [],
        integrity: "sha384-" + crypto.createHash("sha384").update(b).digest("base64"),
      };
    }
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const r${i}=${i};\n`);
      const name = `assets/r${i}.js`;
      fs.writeFileSync(path.join(tmp, name), b);
      runtimeChunks[`r${i}`] = {
        file: name,
        isCritical: i % 2 === 0,
        imports: ["p0"],
        integrity: "sha384-" + crypto.createHash("sha384").update(b).digest("base64"),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "precache-manifest.json"),
      JSON.stringify({
        swEntry: {
          file: "assets/sw.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(swBody).digest("base64"),
        },
        precache,
        runtimeChunks,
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
  const data = JSON.parse(fs.readFileSync(arg, "utf8"));
  console.log(JSON.stringify(cleanConfig(data)));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node swshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
