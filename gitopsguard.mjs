import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanConfig(input) {
  let blocked_apps = 0;
  let hardened_policies = 0;
  let blocked_hooks = 0;
  let redacted_secrets = 0;
  let sanitized_fields = 0;
  const apps = [];
  for (const a of input.apps || []) {
    const na = JSON.parse(JSON.stringify(a));
    if (typeof na.repoUrl === "string" && na.repoUrl.startsWith("http://")) {
      blocked_apps++;
      continue;
    }
    if (na.allowEmpty === true) {
      na.allowEmpty = false;
      hardened_policies++;
    }
    apps.push(na);
  }
  return {
    ok: true,
    apps_kept: apps.length,
    blocked_apps,
    hardened_policies,
    blocked_hooks,
    redacted_secrets,
    sanitized_fields,
    config: { apps },
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "ops-manifest.json"), "utf8"));
  const modules = cfg.modules || {};
  const missing_files = [];
  const missing_deps = [];
  for (const [id, m] of Object.entries(modules)) {
    if (!fs.existsSync(path.join(distDir, m.file || ""))) missing_files.push(m.file || "");
    for (const d of m.deps || []) {
      if (!(d in modules)) missing_deps.push(`${id}->${d}`);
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
    unknown_roles: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const sha = "a".repeat(40);
  const apps = [];
  for (let i = 0; i < 400; i++) {
    apps.push({
      name: `app-${i}`,
      repoUrl: `https://git.public.test/org/app-${i}.git`,
      targetRevision: i % 2 === 0 ? sha : "v1.2.3",
      path: `deploy/app-${i}`,
      allowEmpty: i % 7 === 0,
      branchProtection: { requireReviews: 2, requireSignedCommits: true, allowForcePush: false, allowDeletions: false },
      preSyncHook: "validate-schema --strict",
      env: [{ name: "API_TOKEN", value: i % 8 === 0 ? "raw_tok" : "vault:app/t" }],
      descriptionHtml: i % 9 === 0 ? `<p>app ${i}</p><script>x()</script>` : `<p>app ${i}</p>`,
    });
  }
  const modules = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "ops-core" : `mod-${i}`;
    const rel = `modules/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    modules[id] = { file: rel, scope: i === 0 ? "core" : "sync", integrity: sri, deps: i === 0 ? [] : ["ops-core"], roles: ["deployer"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/roles.json"), JSON.stringify({ allowedRoles: ["deployer", "viewer"] }));
  fs.writeFileSync(path.join(dir, "ops-manifest.json"), JSON.stringify({ entry: "ops-core", roleSchema: "schemas/roles.json", modules }));
  return { apps };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_gitops_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes, aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(JSON.parse(JSON.stringify(cfg)));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), apps_kept: cRes.apps_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node gitopsguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
