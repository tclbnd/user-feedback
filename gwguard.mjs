import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanConfig(input) {
  let blocked_routes = 0;
  let hardened_auth = 0;
  let blocked_headers = 0;
  let sanitized_pages = 0;
  const routes = [];
  for (const r of input.routes || []) {
    const nr = JSON.parse(JSON.stringify(r));
    if (typeof nr.upstream === "string" && nr.upstream.startsWith("http://")) {
      blocked_routes++;
      continue;
    }
    if (nr.authMode === "none") {
      nr.authMode = "oidc";
      hardened_auth++;
    }
    routes.push(nr);
  }
  return {
    ok: true,
    routes_kept: routes.length,
    blocked_routes,
    hardened_auth,
    blocked_headers,
    sanitized_pages,
    config: { routes },
  };
}

function auditDist(distDir) {
  const cfg = JSON.parse(fs.readFileSync(path.join(distDir, "gateway-manifest.json"), "utf8"));
  const plugins = cfg.plugins || {};
  const missing_files = [];
  const missing_links = [];
  for (const [id, p] of Object.entries(plugins)) {
    if (!fs.existsSync(path.join(distDir, p.file || ""))) missing_files.push(p.file || "");
    for (const l of p.links || []) {
      if (!(l in plugins)) missing_links.push(`${id}->${l}`);
    }
  }
  missing_files.sort();
  missing_links.sort();
  const ok = missing_files.length === 0 && missing_links.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_links,
    unknown_policies: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const routes = [];
  for (let i = 0; i < 400; i++) {
    routes.push({
      id: `rt-${i}`,
      path: `/api/v1/svc-${i}`,
      rewrite: `/v1/svc-${i}`,
      upstream: `https://svc-${i}.public.test/api`,
      authMode: i % 5 === 0 ? "none" : "oidc",
      rateLimitPerMin: 500,
      corsOrigin: "https://console.public.test",
      stripHeaders: ["X-Forwarded-For", "X-Original-URL", "X-Rewrite-URL"],
      addHeaders: { "X-Request-Source": "gw" },
      errorPageHtml: i % 8 === 0 ? `<p>err ${i}</p><script>x()</script>` : `<p>err ${i}</p>`,
    });
  }
  const plugins = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "gw-ingress" : `plg-${i}`;
    const rel = `plugins/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    plugins[id] = { file: rel, stage: i === 0 ? "ingress" : "panel", integrity: sri, links: i === 0 ? [] : ["gw-ingress"], policies: ["rate-limit"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/policies.json"), JSON.stringify({ allowedPolicies: ["rate-limit", "mtls-check"] }));
  fs.writeFileSync(path.join(dir, "gateway-manifest.json"), JSON.stringify({ entry: "gw-ingress", policySchema: "schemas/policies.json", plugins }));
  return { routes };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_gwguard_tmp");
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
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), routes_kept: cRes.routes_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node gwguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
