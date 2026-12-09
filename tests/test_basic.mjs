import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("oauthguard.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe OIDC config", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "oidc-t1-"));
  try {
    const fp = path.join(tmp, "o.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        provider: {
          issuer: "https://idp.public.test",
          jwks_uri: "https://idp.public.test/jwks.json",
          id_token_signing_alg_values_supported: ["RS256", "ES256"],
          code_challenge_methods_supported: ["S256"],
        },
        clients: [{
          client_id: "web",
          redirect_uris: ["https://app.public.test/callback"],
          grant_types: ["authorization_code"],
          response_types: ["code"],
          require_pkce: true,
          pkce_method: "S256",
          client_secret: "vault:oauth/web",
        }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_alg, 0);
    assert.equal(res.blocked_redirect, 0);
    assert.equal(res.blocked_flow, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid auth SDK dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "oidc-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sdk = Buffer.from("export const sdk=1;\n");
    fs.writeFileSync(path.join(assets, "auth-sdk.js"), sdk);
    fs.writeFileSync(path.join(assets, "oidc.json"), JSON.stringify({ scopes_supported: ["openid", "email"] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "auth-manifest.json"),
      JSON.stringify({
        sdkEntry: { file: "assets/auth-sdk.js", integrity: sri(sdk) },
        oidcConfigFile: "assets/oidc.json",
        adapters: { a: { file: "assets/auth-sdk.js", scopes: ["openid"], imports: [], integrity: sri(sdk) } },
        modules: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
