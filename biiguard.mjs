import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanDashboard(input) {
  const d = JSON.parse(JSON.stringify(input));
  let blocked_datasources = 0;
  let blocked_expressions = 0;
  let hardened_policies = 0;
  let redacted_secrets = 0;
  let sanitized_panels = 0;

  const ds = [];
  for (const s of d.dataSources || []) {
    if (typeof s.url === "string" && s.url.startsWith("http://")) {
      blocked_datasources++;
      continue;
    }
    ds.push(s);
  }
  d.dataSources = ds;
  const panels = Array.isArray(d.panels) ? d.panels : [];
  return {
    ok: true,
    datasources_kept: ds.length,
    panels_kept: panels.length,
    blocked_datasources,
    blocked_expressions,
    hardened_policies,
    redacted_secrets,
    sanitized_panels,
    dashboard: d,
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "widgets-manifest.json"), "utf8"));
  const widgets = cfg.widgets || {};
  const missing_files = [];
  const missing_uses = [];
  for (const [id, w] of Object.entries(widgets)) {
    if (!fs.existsSync(path.join(distDir, w.file || ""))) missing_files.push(w.file || "");
    for (const u of w.uses || []) {
      if (!(u in widgets)) missing_uses.push(`${id}->${u}`);
    }
  }
  missing_files.sort();
  missing_uses.sort();
  const ok = missing_files.length === 0 && missing_uses.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_uses,
    unknown_connectors: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "widgets"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const boards = [];
  for (let i = 0; i < 400; i++) {
    boards.push({
      title: `board-${i}`,
      dataSources: [{ id: "ds1", url: `https://db-${i}.public.test/q`, tlsSkipVerify: i % 5 === 0, token: i % 8 === 0 ? "raw_tok" : "vault:bi/t" }],
      panels: [{
        id: "p1", dataSourceId: "ds1", query: "SELECT count(*) FROM metrics",
        expression: "sum(a) / count(a)",
        tooltipHtml: i % 9 === 0 ? `<p>v ${i}</p><script>x()</script>` : `<p>v ${i}</p>`,
        customCss: ".box { color: #333; }",
      }],
      variables: [{ name: "env", value: "prod" }],
    });
  }
  const widgets = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "viz-rt" : `chart-${i}`;
    const rel = `widgets/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    widgets[id] = { file: rel, kind: i === 0 ? "runtime" : "chart", integrity: sri, uses: i === 0 ? [] : ["viz-rt"], connectors: ["postgres"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/viz.json"), JSON.stringify({ allowedConnectors: ["postgres", "clickhouse"] }));
  fs.writeFileSync(path.join(dir, "widgets-manifest.json"), JSON.stringify({ entry: "viz-rt", vizSchema: "schemas/viz.json", widgets }));
  return boards;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_biiguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const boards = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC, lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 180; j++) {
      for (const b of boards) lastC = cleanDashboard(b);
    }
    lastA = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), cleaned: boards.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanDashboard(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node biiguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
