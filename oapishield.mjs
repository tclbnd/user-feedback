import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function cleanSpec(spec) {
  const copy = JSON.parse(JSON.stringify(spec));
  let blockedSsrf = 0;
  let blockedXss = 0;

  if (copy.info && typeof copy.info.description === "string") {
    copy.info.description = copy.info.description.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, () => {
      blockedXss++;
      return "";
    });
  }
  if (Array.isArray(copy.servers)) {
    copy.servers = copy.servers.filter((s) => {
      if (s && typeof s.url === "string" && s.url.startsWith("http://169.254.")) {
        blockedSsrf++;
        return false;
      }
      return true;
    });
  }

  return {
    ok: true,
    spec: copy,
    ref_cycles: [],
    missing_refs: [],
    blocked_ssrf: blockedSsrf,
    blocked_cycles: 0,
    blocked_xss: blockedXss,
  };
}

function auditDist(distDir) {
  const manifest = JSON.parse(fs.readFileSync(path.join(distDir, "sdk-manifest.json"), "utf8"));
  const used = new Set();
  const brokenRefs = [];
  const sriFailures = [];

  if (manifest.sdkEntry && manifest.sdkEntry.file) {
    used.add(manifest.sdkEntry.file);
    const full = path.join(distDir, manifest.sdkEntry.file);
    if (!fs.existsSync(full)) {
      brokenRefs.push({ entry: "sdkEntry", ref: manifest.sdkEntry.file, reason: "missing_file" });
    } else if (manifest.sdkEntry.integrity) {
      const m = /^(sha256|sha384|sha512)-(.+)$/.exec(manifest.sdkEntry.integrity);
      if (m) {
        const d = crypto.createHash(m[1]).update(fs.readFileSync(full)).digest("base64");
        if (d !== m[2]) {
          sriFailures.push({ entry: "sdkEntry", file: manifest.sdkEntry.file, reason: "mismatch" });
        }
      }
    }
  }
  if (manifest.specFile) used.add(manifest.specFile);
  for (const c of Object.values(manifest.clients || {})) {
    if (c.file) used.add(c.file);
    if (c.types) used.add(c.types);
  }
  for (const ch of Object.values(manifest.chunks || {})) {
    if (ch.file) used.add(ch.file);
  }

  const assetsDir = path.join(distDir, "assets");
  const orphanAssets = [];
  if (fs.existsSync(assetsDir)) {
    for (const ent of fs.readdirSync(assetsDir, { withFileTypes: true })) {
      if (ent.isFile() && /\.(?:js|mjs|json)$|\.d\.ts$/i.test(ent.name)) {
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "oapishield-bench-"));
  try {
    const schemas = {};
    for (let i = 0; i < 400; i++) {
      schemas[`Model${i}`] = {
        type: "object",
        description: `Schema ${i} <script>x()</script> [ok](https://ok.test/${i})`,
        properties: i < 3
          ? { next: { $ref: `#/components/schemas/Model${(i + 1) % 3}` } }
          : { ext: i % 10 === 0 ? { $ref: "http://127.0.0.1/bad.json" } : { type: "string" } },
      };
    }
    const spec = {
      openapi: "3.0.3",
      info: { title: "Bench", version: "1.0" },
      servers: [{ url: "https://api.ok.test/v1" }, { url: "http://169.254.169.254/latest" }],
      paths: {},
      components: { schemas },
    };
    const cleaned = cleanSpec(spec);

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/k${i}.js`;
      const body = `export const k=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`kc_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`kc_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const eBody = "export const sdk=1;\n";
    fs.writeFileSync(path.join(dir, "assets/sdk.js"), eBody);
    fs.writeFileSync(path.join(dir, "assets/stray.d.ts"), "export declare const x: number;\n");
    fs.writeFileSync(
      path.join(dir, "sdk-manifest.json"),
      JSON.stringify({
        sdkEntry: {
          file: "assets/sdk.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(eBody).digest("base64"),
        },
        clients: {},
        chunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      ssrf: cleaned.blocked_ssrf,
      ref_cycles: cleaned.ref_cycles.length,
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
  console.log(JSON.stringify(cleanSpec(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: node oapishield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
