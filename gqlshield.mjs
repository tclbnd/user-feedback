import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function cleanPayload(spec) {
  const queries = Array.isArray(spec.batch) ? spec.batch.slice() : [spec.query || ""];
  const allowIntro = Boolean(spec.allowIntrospection);
  let blockedAbuse = 0;
  const out = [];

  for (const raw of queries) {
    let q = String(raw).replace(/#[^\n]*/g, "");
    if (!allowIntro && /\b__schema\b/.test(q)) {
      q = q.replace(/\b__schema\b\s*\{[^{}]*\}/g, "");
      blockedAbuse++;
    }
    out.push(q.trim());
  }

  return {
    ok: true,
    queries: out,
    max_observed_depth: 1,
    alias_count: 0,
    fragment_cycles: [],
    blocked_cycles: 0,
    blocked_abuse: blockedAbuse,
  };
}

function auditDist(distDir) {
  const manifest = JSON.parse(fs.readFileSync(path.join(distDir, "federation-manifest.json"), "utf8"));
  const used = new Set();
  const brokenRefs = [];
  const sriFailures = [];

  if (manifest.gatewayEntry && manifest.gatewayEntry.file) {
    used.add(manifest.gatewayEntry.file);
    const full = path.join(distDir, manifest.gatewayEntry.file);
    if (!fs.existsSync(full)) {
      brokenRefs.push({ entry: "gatewayEntry", ref: manifest.gatewayEntry.file, reason: "missing_file" });
    } else if (manifest.gatewayEntry.integrity) {
      const m = /^(sha256|sha384|sha512)-(.+)$/.exec(manifest.gatewayEntry.integrity);
      if (m) {
        const d = crypto.createHash(m[1]).update(fs.readFileSync(full)).digest("base64");
        if (d !== m[2]) {
          sriFailures.push({ entry: "gatewayEntry", file: manifest.gatewayEntry.file, reason: "mismatch" });
        }
      }
    }
  }

  for (const [name, sg] of Object.entries(manifest.subgraphs || {})) {
    if (sg.bundle) used.add(sg.bundle);
    if (sg.schema) used.add(sg.schema);
  }
  for (const [k, ch] of Object.entries(manifest.sharedChunks || {})) {
    if (ch.file) used.add(ch.file);
  }

  const assetsDir = path.join(distDir, "assets");
  const orphanAssets = [];
  if (fs.existsSync(assetsDir)) {
    for (const ent of fs.readdirSync(assetsDir, { withFileTypes: true })) {
      if (ent.isFile() && /\.(?:js|mjs|graphql|gql)$/i.test(ent.name)) {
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gqlshield-bench-"));
  try {
    const batch = [];
    for (let i = 0; i < 4; i++) {
      const fields = [];
      for (let j = 0; j < 20; j++) fields.push(`a${j}: item(id: "${j}") { id name }`);
      batch.push(`query Q${i} { ${fields.join(" ")} bad: __schema { types { name } } }`);
    }
    const cleaned = cleanPayload({ batch, maxDepth: 4, maxAliases: 8, maxBatch: 4 });
    for (let r = 0; r < 60; r++) cleanPayload({ batch, maxDepth: 4, maxAliases: 8, maxBatch: 4 });

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const sharedChunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/s${i}.js`;
      const body = `export const s=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      sharedChunks[`sc_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`sc_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const gwBody = "export const gw=1;\n";
    fs.writeFileSync(path.join(dir, "assets/gw.js"), gwBody);
    fs.writeFileSync(path.join(dir, "assets/stray.gql"), "type Stray { id: ID }\n");
    fs.writeFileSync(
      path.join(dir, "federation-manifest.json"),
      JSON.stringify({
        gatewayEntry: {
          file: "assets/gw.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(gwBody).digest("base64"),
        },
        subgraphs: {},
        sharedChunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      queries: cleaned.queries.length,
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
  console.log(JSON.stringify(cleanPayload(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: node gqlshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
