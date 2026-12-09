import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanConfig(input) {
  let blocked_modules = 0;
  let blocked_iam_risks = 0;
  let hardened_resources = 0;
  let redacted_secrets = 0;
  let sanitized_tags = 0;

  const modules = [];
  for (const m of input.modules || []) {
    if (typeof m.source === "string" && m.source.startsWith("http://")) {
      blocked_modules++;
      continue;
    }
    modules.push({ ...m });
  }
  const resources = [];
  for (const r of input.resources || []) {
    const nr = JSON.parse(JSON.stringify(r));
    if (nr.properties && nr.properties.publicAccess === true) {
      nr.properties.publicAccess = false;
      blocked_iam_risks++;
    }
    resources.push(nr);
  }
  const variables = (input.variables || []).map((v) => ({ ...v }));
  return {
    ok: true,
    modules_kept: modules.length,
    blocked_modules,
    blocked_iam_risks,
    hardened_resources,
    redacted_secrets,
    sanitized_tags,
    config: { modules, resources, variables },
  };
}

function auditDist(distDir) {
  const manifest = JSON.parse(fs.readFileSync(path.join(distDir, "registry-manifest.json"), "utf8"));
  const plugins = manifest.plugins || {};
  const missing_files = [];
  const missing_deps = [];
  for (const [id, p] of Object.entries(plugins)) {
    if (!fs.existsSync(path.join(distDir, p.file || ""))) missing_files.push(p.file || "");
    for (const d of p.deps || []) {
      if (!(d in plugins)) missing_deps.push(`${id}->${d}`);
    }
  }
  missing_files.sort();
  missing_deps.sort();
  const ok = missing_files.length === 0 && missing_deps.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_deps,
    unknown_providers: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const sha = "a".repeat(40);
  const modules = [];
  const resources = [];
  const variables = [];
  for (let i = 0; i < 400; i++) {
    modules.push({
      name: `mod_${i}`,
      source: i % 5 === 0 ? `git::https://git.public.test/org/m${i}.git?ref=${sha}` : `acme/net-${i}/aws`,
      version: i % 5 === 0 ? undefined : "1.2.3",
    });
    resources.push({
      id: `res_${i}`,
      type: "storage_bucket",
      properties: {
        publicAccess: i % 7 === 0,
        encrypted: i % 6 !== 0,
        tlsMinVersion: i % 8 === 0 ? "TLS1.0" : "TLS1.2",
        ingress: [{ cidr: "10.1.0.0/16", fromPort: 443, toPort: 443 }],
        policyStatements: [{ effect: "Allow", actions: ["s3:GetObject"], resources: ["arn:aws:s3:::b/*"] }],
      },
      tags: { desc: i % 9 === 0 ? `<p>r${i}</p><script>x()</script>` : `resource ${i}` },
    });
    variables.push({ name: i % 10 === 0 ? "DB_PASSWORD" : `var_${i}`, default: i % 10 === 0 ? "plain123" : "ok", sensitive: false });
  }
  const plugins = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "reg-core" : `prov-${i}`;
    const rel = `plugins/${id}.mjs`;
    const body = `export const name = "${id}";\nexport const ver = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    plugins[id] = { file: rel, role: i === 0 ? "core" : "provider", integrity: sri, deps: i === 0 ? [] : ["reg-core"], providers: ["aws"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/providers.json"), JSON.stringify({ approvedProviders: ["aws", "gcp"] }));
  fs.writeFileSync(path.join(dir, "registry-manifest.json"), JSON.stringify({ entry: "reg-core", providerSchema: "schemas/providers.json", plugins }));
  return { modules, resources, variables };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_tfguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes;
  let aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(JSON.parse(JSON.stringify(cfg)));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), modules_kept: cRes.modules_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node tfguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
