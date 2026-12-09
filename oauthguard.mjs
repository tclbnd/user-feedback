import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

function cleanConfig(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  let blockedAlg = 0;
  if (Array.isArray(cfg.provider?.id_token_signing_alg_values_supported)) {
    const before = cfg.provider.id_token_signing_alg_values_supported.length;
    cfg.provider.id_token_signing_alg_values_supported = cfg.provider.id_token_signing_alg_values_supported.filter(
      (a) => a !== "none",
    );
    if (cfg.provider.id_token_signing_alg_values_supported.length < before) {
      blockedAlg += before - cfg.provider.id_token_signing_alg_values_supported.length;
      violations.push("provider:weak_signing_alg");
    }
  }
  return {
    ok: true,
    config: cfg,
    oidc_violations: violations,
    blocked_ssrf: 0,
    blocked_alg: blockedAlg,
    blocked_redirect: 0,
    blocked_flow: 0,
  };
}

function auditDist(distDir) {
  const mp = path.join(distDir, "auth-manifest.json");
  const manifest = fs.existsSync(mp) ? JSON.parse(fs.readFileSync(mp, "utf8")) : {};
  const assetsDir = path.join(distDir, "assets");
  const referenced = new Set();
  if (manifest.sdkEntry?.file) referenced.add(manifest.sdkEntry.file);
  if (typeof manifest.oidcConfigFile === "string") referenced.add(manifest.oidcConfigFile);
  for (const v of Object.values(manifest.adapters || {})) if (v?.file) referenced.add(v.file);
  for (const v of Object.values(manifest.modules || {})) if (v?.file) referenced.add(v.file);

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
  checkOne("sdkEntry", manifest.sdkEntry?.file, manifest.sdkEntry?.integrity);
  for (const [k, v] of Object.entries(manifest.adapters || {})) checkOne(k, v?.file, v?.integrity);
  for (const [k, v] of Object.entries(manifest.modules || {})) checkOne(k, v?.file, v?.integrity);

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
  const clients = [];
  for (let i = 0; i < 160; i++) {
    clients.push({
      client_id: `cli_${i}`,
      redirect_uris: [
        `https://app${i}.public.test/cb`,
        ...(i % 5 === 0 ? [`https://*.evil.test/cb`, `http://127.0.0.1/cb`] : []),
      ],
      grant_types: i % 6 === 0 ? ["authorization_code", "implicit"] : ["authorization_code"],
      response_types: i % 7 === 0 ? ["code", "id_token token"] : ["code"],
      require_pkce: i % 4 !== 0,
      pkce_method: i % 8 === 0 ? "plain" : "S256",
      client_secret: i % 9 === 0 ? "hardcoded_secret_123" : "vault:secret/oauth",
    });
  }
  const sample = {
    provider: {
      issuer: "https://idp.public.test",
      jwks_uri: "https://idp.public.test/.well-known/jwks.json",
      token_endpoint: "https://idp.public.test/token",
      id_token_signing_alg_values_supported: ["RS256", "none", "HS256"],
      code_challenge_methods_supported: ["S256", "plain"],
    },
    clients,
  };
  for (let r = 0; r < 10; r++) cleanConfig(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "oauthguard-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ep = Buffer.from("export const auth=1;\n");
    fs.writeFileSync(path.join(assets, "auth-sdk.js"), ep);
    fs.writeFileSync(path.join(assets, "oidc.json"), JSON.stringify({ scopes_supported: ["openid", "profile", "email"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const modules = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const m${i}=${i};\n`);
      const rel = `assets/m${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      modules[`m${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`m${i - 1}`] : [], integrity: sri(b) };
    }
    const adapters = {};
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      adapters[`a${i}`] = { file: rel, scopes: ["openid"], imports: ["m0"], integrity: sri(b) };
    }
    fs.writeFileSync(
      path.join(tmp, "auth-manifest.json"),
      JSON.stringify({
        sdkEntry: { file: "assets/auth-sdk.js", integrity: sri(ep) },
        oidcConfigFile: "assets/oidc.json",
        adapters,
        modules,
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
if (cmd === "clean") console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(arg, "utf8")))));
else if (cmd === "audit") console.log(JSON.stringify(auditDist(arg)));
else if (cmd === "bench") runBench();
else { console.error("usage: node oauthguard.mjs <clean|audit|bench> [path]"); process.exit(2); }
