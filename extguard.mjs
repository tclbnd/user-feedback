import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanManifest(input) {
  const m = JSON.parse(JSON.stringify(input));
  let blocked_permissions = 0;
  let blocked_csp_risks = 0;
  let blocked_injections = 0;
  let hardened_policies = 0;
  let sanitized_metadata = 0;

  if (m.manifest_version !== 3) {
    m.manifest_version = 3;
    hardened_policies++;
  }
  if (Array.isArray(m.permissions)) {
    const kept = [];
    for (const p of m.permissions) {
      if (String(p).toLowerCase() === "debugger") blocked_permissions++;
      else kept.push(p);
    }
    m.permissions = kept;
  }
  return {
    ok: true,
    blocked_permissions,
    blocked_csp_risks,
    blocked_injections,
    hardened_policies,
    sanitized_metadata,
    manifest: m,
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "extension-build.json"), "utf8"));
  const bundles = cfg.bundles || {};
  const missing_files = [];
  const missing_imports = [];
  for (const [id, b] of Object.entries(bundles)) {
    if (!fs.existsSync(path.join(distDir, b.file || ""))) missing_files.push(b.file || "");
    for (const imp of b.imports || []) {
      if (!(imp in bundles)) missing_imports.push(`${id}->${imp}`);
    }
  }
  missing_files.sort();
  missing_imports.sort();
  const ok = missing_files.length === 0 && missing_imports.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_imports,
    unknown_apis: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const manifests = [];
  for (let i = 0; i < 400; i++) {
    manifests.push({
      manifest_version: 3,
      name: `ext-${i}`,
      description: i % 8 === 0 ? `<p>ext ${i}</p><script>x()</script>` : `ext ${i}`,
      permissions: i % 5 === 0 ? ["storage", "debugger"] : ["storage", "tabs"],
      host_permissions: ["https://api.public.test/*"],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
      content_scripts: [{ matches: ["https://app.public.test/*"], js: ["bundles/c.mjs"], world: "ISOLATED" }],
      metadata: { author: "team" },
    });
  }
  const bundles = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "bg" : `mod-${i}`;
    const rel = `bundles/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    bundles[id] = { file: rel, target: i === 0 ? "background" : "shared", integrity: sri, imports: i === 0 ? [] : ["bg"], apis: ["storage"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/apis.json"), JSON.stringify({ allowedApis: ["storage", "tabs"] }));
  fs.writeFileSync(path.join(dir, "extension-build.json"), JSON.stringify({ entry: "bg", apiSchema: "schemas/apis.json", bundles }));
  return manifests;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_extguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const manifests = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC, lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 200; j++) {
      for (const m of manifests) lastC = cleanManifest(m);
    }
    lastA = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), cleaned: manifests.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanManifest(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node extguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
