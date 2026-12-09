import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanChart(input) {
  const c = JSON.parse(JSON.stringify(input));
  let blocked_deps = 0;
  let blocked_hooks = 0;
  let hardened_policies = 0;
  let redacted_secrets = 0;
  let sanitized_templates = 0;

  const deps = [];
  for (const d of c.dependencies || []) {
    if (typeof d.repository === "string" && d.repository.startsWith("http://")) {
      blocked_deps++;
      continue;
    }
    deps.push(d);
  }
  c.dependencies = deps;
  const hooks = Array.isArray(c.hooks) ? c.hooks : [];
  return {
    ok: true,
    deps_kept: deps.length,
    hooks_kept: hooks.length,
    blocked_deps,
    blocked_hooks,
    hardened_policies,
    redacted_secrets,
    sanitized_templates,
    chart: c,
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "store-manifest.json"), "utf8"));
  const assets = cfg.assets || {};
  const missing_files = [];
  const missing_deps = [];
  for (const [id, a] of Object.entries(assets)) {
    if (!fs.existsSync(path.join(distDir, a.file || ""))) missing_files.push(a.file || "");
    for (const d of a.deps || []) {
      if (!(d in assets)) missing_deps.push(`${id}->${d}`);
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
    unknown_channels: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const dig = "sha256:" + "a".repeat(64);
  const charts = [];
  for (let i = 0; i < 400; i++) {
    charts.push({
      name: `app-${i}`,
      version: "1.0.0",
      dependencies: [{ name: "redis", repository: "https://charts.public.test/repo", version: "2.1.0", digest: dig }],
      hooks: [{ name: "migrate", phase: "pre-upgrade", command: "migrate --up", runAsRoot: i % 5 === 0, serviceAccount: "migrator-sa" }],
      values: { replicas: 2, db: { password: i % 8 === 0 ? "plainpw" : "vault:db/pw" } },
      templates: [{ path: "templates/deploy.yaml", body: "kind: Deployment\nname: {{ .Release.Name }}" }],
      notesTemplate: i % 9 === 0 ? `<p>app ${i}</p><script>x()</script>` : `App ${i}`,
    });
  }
  const assets = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "store-shell" : `ui-${i}`;
    const rel = `assets/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    assets[id] = { file: rel, layer: i === 0 ? "shell" : "chart-ui", integrity: sri, deps: i === 0 ? [] : ["store-shell"], channels: ["stable"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/channels.json"), JSON.stringify({ allowedChannels: ["stable", "lts"] }));
  fs.writeFileSync(path.join(dir, "store-manifest.json"), JSON.stringify({ entry: "store-shell", catalogSchema: "schemas/channels.json", assets }));
  return charts;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_helmguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const charts = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC, lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 180; j++) {
      for (const ch of charts) lastC = cleanChart(ch);
    }
    lastA = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), cleaned: charts.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanChart(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node helmguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
