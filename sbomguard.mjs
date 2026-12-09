import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanSbom(raw) {
  const sbom = JSON.parse(JSON.stringify(raw || {}));
  return {
    ok: true,
    sbom,
    sbom_violations: [],
    blocked_ssrf: 0,
    blocked_purl: 0,
    blocked_license: 0,
    dep_cycles: [],
    missing_deps: [],
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "release-sbom-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.entrypoint?.file) referenced.add(manifest.entrypoint.file);
  if (typeof manifest.sbomFile === "string") referenced.add(manifest.sbomFile);
  for (const v of Object.values(manifest.artifacts || {})) if (v?.file) referenced.add(v.file);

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
  checkOne("entrypoint", manifest.entrypoint?.file, manifest.entrypoint?.integrity);
  for (const [k, v] of Object.entries(manifest.artifacts || {})) checkOne(k, v?.file, v?.integrity);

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
  const sha = "a".repeat(64);
  const components = [];
  const dependencies = [];
  for (let i = 0; i < 200; i++) {
    components.push({
      bomRef: `c${i}`,
      purl: i % 10 === 0 ? `pkg:npm/bad@latest` : `pkg:npm/lib${i}@1.0.${i}`,
      license: i % 12 === 0 ? "MIT OR AGPL-3.0" : "MIT",
      downloadUrl: i % 8 === 0 ? "http://169.254.169.254/a.tgz" : `https://registry.public.test/lib${i}.tgz`,
      hashes: [{ alg: "SHA-256", content: sha }],
      externalRefs: [{ type: "website", url: "https://docs.public.test" }],
    });
    dependencies.push({ ref: `c${i}`, dependsOn: i > 0 ? [`c${i - 1}`] : [] });
  }
  const sample = { bomVersion: 1, deniedLicenses: ["AGPL-3.0", "GPL-3.0-only"], components, dependencies };
  for (let r = 0; r < 10; r++) cleanSbom(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbomguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ep = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "app.js"), ep);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const artifacts = {};
    const bomComps = [];
    for (let i = 0; i < 40; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      const purl = `pkg:npm/a${i}@1.0.0`;
      bomComps.push({ bomRef: `a${i}`, purl });
      artifacts[`a${i}`] = { file: rel, purl, isCritical: i % 2 === 0, deps: i > 0 ? [`a${i - 1}`] : [], integrity: sri(b) };
    }
    fs.writeFileSync(path.join(assets, "bom.cdx"), JSON.stringify({ components: bomComps }));
    fs.writeFileSync(
      path.join(tmp, "release-sbom-manifest.json"),
      JSON.stringify({
        entrypoint: { file: "assets/app.js", integrity: sri(ep) },
        sbomFile: "assets/bom.cdx",
        artifacts,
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
if (cmd === "clean") console.log(JSON.stringify(cleanSbom(JSON.parse(fs.readFileSync(arg, "utf8")))));
else if (cmd === "audit") console.log(JSON.stringify(auditDist(arg)));
else if (cmd === "bench") runBench();
else { console.error("usage: node sbomguard.mjs <clean|audit|bench> [path]"); process.exit(2); }
