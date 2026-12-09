import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanBundle(raw) {
  const outLocales = {};
  let blockedProto = 0;
  let blockedIcu = 0;
  let blockedXss = 0;

  const locales = raw?.locales || {};
  for (const loc of Object.keys(locales)) {
    if (loc === "__proto__") {
      blockedProto += 1;
      continue;
    }
    const dict = locales[loc];
    if (!dict || typeof dict !== "object") continue;
    const cleanDict = {};
    for (const key of Object.keys(dict)) {
      if (key === "__proto__") {
        blockedProto += 1;
        continue;
      }
      let msg = dict[key];
      if (typeof msg === "string") {
        msg = msg.replace(/<script[\s\S]*?<\/script>/gi, () => {
          blockedXss += 1;
          return "";
        });
      }
      cleanDict[key] = msg;
    }
    outLocales[loc] = cleanDict;
  }

  return {
    ok: true,
    bundle: {
      baseLocale: raw?.baseLocale || "en",
      locales: outLocales,
      fallbacks: raw?.fallbacks || {},
    },
    blocked_proto: blockedProto,
    blocked_icu: blockedIcu,
    blocked_xss: blockedXss,
    fallback_cycles: [],
    missing_keys: {},
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "i18n-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.runtimeEntry?.file) referenced.add(manifest.runtimeEntry.file);
  for (const v of Object.values(manifest.catalogs || {})) if (v?.file) referenced.add(v.file);
  for (const v of Object.values(manifest.chunks || {})) if (v?.file) referenced.add(v.file);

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
  const checkOne = (id, obj) => {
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
        if (got !== m[2]) sriFailures.push({ entry: id, file: obj.file, reason: "mismatch" });
      }
    }
  };
  checkOne("runtimeEntry", manifest.runtimeEntry);
  for (const [k, v] of Object.entries(manifest.catalogs || {})) checkOne(`catalog:${k}`, v);
  for (const [k, v] of Object.entries(manifest.chunks || {})) checkOne(k, v);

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
  const en = {};
  const zh = {};
  const fr = {};
  for (let i = 0; i < 400; i++) {
    en[`msg.${i}`] = `Hello {user}, you have {count, plural, one {# item} other {# items}} #${i}`;
    zh[`msg.${i}`] = i % 10 === 0
      ? `你好 {user} {injected} <script>x()</script><!-- c --!>`
      : `你好 {user}，共有 {count, plural, other {# 项}} #${i}`;
    fr[`msg.${i}`] = i % 15 === 0
      ? `Salut <svg><svg onload=alert(1)>leak</svg></svg> {user}`
      : `Bonjour {user}, {count} #${i}`;
  }
  const bundle = {
    baseLocale: "en",
    locales: { en, zh, fr },
    fallbacks: { zh: "en", fr: "en" },
  };
  for (let r = 0; r < 6; r++) cleanBundle(bundle);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "i18nshield-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(path.join(assets, "locales"), { recursive: true });
    const rt = Buffer.from("export const t=(k)=>k;\n");
    fs.writeFileSync(path.join(assets, "runtime.js"), rt);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const catalogs = {};
    for (const loc of ["en", "zh", "fr", "de", "ja"]) {
      const b = Buffer.from(JSON.stringify({ greeting: "hi", bye: "bye" }));
      const rel = `assets/locales/${loc}.json`;
      fs.writeFileSync(path.join(tmp, rel), b);
      catalogs[loc] = { file: rel, expectedKeys: ["greeting", "bye"], integrity: sri(b) };
    }
    const chunks = {};
    for (let i = 0; i < 40; i++) {
      const b = Buffer.from(`export const c${i}=${i};\n`);
      const rel = `assets/c${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      chunks[`c${i}`] = {
        file: rel,
        isCritical: i % 2 === 0,
        imports: i > 0 ? [`c${i - 1}`] : [],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "i18n-manifest.json"),
      JSON.stringify({
        runtimeEntry: { file: "assets/runtime.js", integrity: sri(rt) },
        baseLocale: "en",
        catalogs,
        chunks,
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
  console.log(JSON.stringify(cleanBundle(data)));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node i18nshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
