import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import test from "node:test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { evaluateSession, computeJwkThumbprint, normalizeHtu } from "../src/dpop.mjs";

const NODE_BIN = process.execPath;
const CLI_PATH = fileURLToPath(new URL("../bin/dpop-check.mjs", import.meta.url));
const FIXTURE_DIR = new URL("../fixtures/", import.meta.url);

const readFixture = (name) =>
  JSON.parse(fs.readFileSync(new URL(name, FIXTURE_DIR), "utf8"));

const b64urlJson = (value) => Buffer.from(JSON.stringify(value), "utf8").toString("base64url");
const athOf = (token) => crypto.createHash("sha256").update(Buffer.from(token, "ascii")).digest("base64url");

const DOCUMENTED_RESULT_KEYS = [
  "id", "valid", "jkt", "alg", "htm", "htu", "jti",
  "error_code", "dpop_nonce", "error",
];

// ---------------------------------------------------------------------------
// Test doubles: mint real asymmetric DPoP proofs with node:crypto.
// ---------------------------------------------------------------------------

function makeSigner(alg = "ES256") {
  if (alg === "ES256" || alg === "ES384" || alg === "ES512") {
    const curve = alg === "ES256" ? "P-256" : alg === "ES384" ? "P-384" : "P-521";
    const hash = alg === "ES256" ? "sha256" : alg === "ES384" ? "sha384" : "sha512";
    const pair = crypto.generateKeyPairSync("ec", { namedCurve: curve });
    return {
      alg,
      jwk: pair.publicKey.export({ format: "jwk" }),
      privateJwk: pair.privateKey.export({ format: "jwk" }),
      sign: (data) => crypto.sign(hash, data, { key: pair.privateKey, dsaEncoding: "ieee-p1363" }),
    };
  }
  if (alg === "RS256" || alg === "RS384" || alg === "RS512") {
    const hash = alg === "RS256" ? "sha256" : alg === "RS384" ? "sha384" : "sha512";
    const pair = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
    return {
      alg,
      jwk: pair.publicKey.export({ format: "jwk" }),
      privateJwk: pair.privateKey.export({ format: "jwk" }),
      sign: (data) => crypto.sign(hash, data, pair.privateKey),
    };
  }
  if (alg === "PS256") {
    const pair = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
    return {
      alg,
      jwk: pair.publicKey.export({ format: "jwk" }),
      privateJwk: pair.privateKey.export({ format: "jwk" }),
      sign: (data) =>
        crypto.sign("sha256", data, {
          key: pair.privateKey,
          padding: crypto.constants.RSA_PKCS1_PSS_PADDING,
          saltLength: crypto.constants.RSA_PSS_SALTLEN_DIGEST,
        }),
    };
  }
  if (alg === "EdDSA") {
    const pair = crypto.generateKeyPairSync("ed25519");
    return {
      alg,
      jwk: pair.publicKey.export({ format: "jwk" }),
      privateJwk: pair.privateKey.export({ format: "jwk" }),
      sign: (data) => crypto.sign(null, data, pair.privateKey),
    };
  }
  throw new Error(`unsupported test algorithm ${alg}`);
}

const DEFAULT_HTU = "https://api.example.com/v1/things";
const DEFAULT_NOW = 1700000100;

function buildJwt(signer, { claims = {}, headerOverrides = {}, typ = "dpop+jwt", jwk } = {}) {
  const header = { typ, alg: signer.alg, jwk: jwk ?? signer.jwk, ...headerOverrides };
  const payload = {
    jti: `jti-${crypto.randomBytes(6).toString("hex")}`,
    htm: "GET",
    htu: DEFAULT_HTU,
    iat: DEFAULT_NOW - 10,
    ...claims,
  };
  const head = b64urlJson(header);
  const body = b64urlJson(payload);
  const signature = signer.sign(Buffer.from(`${head}.${body}`));
  return { jwt: `${head}.${body}.${signature.toString("base64url")}`, header, payload };
}

function tokenMetadata(jwk, token, overrides = {}) {
  return {
    [token]: {
      active: true,
      sub: "unit-user",
      cnf: { jkt: computeJwkThumbprint(jwk) },
      nbf: 1700000000,
      exp: 1700003600,
      ...overrides,
    },
  };
}

function makeRequest({
  jwt,
  id = "r",
  now = DEFAULT_NOW,
  method = "GET",
  url = DEFAULT_HTU,
  authToken = "tok-1",
  headers,
  rotate_nonce,
} = {}) {
  const resolvedHeaders =
    headers ??
    [
      ...(authToken ? [["Authorization", `DPoP ${authToken}`]] : []),
      ...(jwt ? [["DPoP", jwt]] : []),
    ];
  const req = { id, now, method, url, headers: resolvedHeaders };
  if (rotate_nonce !== undefined) req.rotate_nonce = rotate_nonce;
  return req;
}

function runSession(requests, { policy = {}, tokens = {} } = {}) {
  return evaluateSession(
    {
      name: "unit-session",
      policy: { allowed_algs: ["ES256", "RS256"], max_age: 300, clock_skew: 60, jti_ttl: 300, ...policy },
      tokens,
      requests,
    },
    "unit-session",
  );
}

const byId = (out) => Object.fromEntries(out.results.map((r) => [r.id, r]));

// ---------------------------------------------------------------------------
// Provided acceptance tests (kept green)
// ---------------------------------------------------------------------------

test("accepts basic bound request fixture", () => {
  const spec = readFixture("basic_token_bind.json");
  const out = evaluateSession(spec);
  assert.equal(out.valid, true);
  assert.equal(out.accepted, 1);
  assert.equal(out.rejected, 0);
  assert.equal(out.results[0].alg, "ES256");
  assert.equal(out.results[0].htm, "GET");
  assert.equal(out.results[0].jkt, "ISOSjsLSA4O8u0-D15GCgj9SFMaZGYPfiTTmSJRF2M4");
});

test("rejects request when DPoP header is absent", () => {
  const out = evaluateSession({
    name: "missing_header",
    requests: [{ id: "m1", now: 1700000100, method: "GET", url: "https://api.example.com/v1/orders", headers: [] }],
  });
  assert.equal(out.valid, false);
  assert.equal(out.rejected, 1);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
});

// ---------------------------------------------------------------------------
// Acceptance fixture: fixtures/gateway_replay_flow.json
// ---------------------------------------------------------------------------

test("gateway replay fixture yields the designed verdict flow", () => {
  const out = evaluateSession(readFixture("gateway_replay_flow.json"));
  const r = byId(out);

  assert.equal(out.name, "gateway_replay_flow");
  assert.equal(out.accepted, 3);
  assert.equal(out.rejected, 3);
  assert.equal(out.valid, false);

  assert.equal(r.r1_norm_ok.valid, true);
  assert.equal(r.r1_norm_ok.error_code, null);
  assert.equal(r.r1_norm_ok.alg, "ES256");
  assert.equal(r.r1_norm_ok.jkt, "ISOSjsLSA4O8u0-D15GCgj9SFMaZGYPfiTTmSJRF2M4");
  assert.equal(r.r1_norm_ok.htm, "GET");
  assert.equal(r.r1_norm_ok.htu, "https://api.example.com/v2/ledger");
  assert.equal(r.r1_norm_ok.jti, "jti-gw-01");
  assert.equal(r.r1_norm_ok.dpop_nonce, null);

  assert.equal(r.r2_rs256_ok.valid, true);
  assert.equal(r.r2_rs256_ok.alg, "RS256");
  assert.equal(r.r2_rs256_ok.jkt, "fD5ZKY_3zN6gehW0jaBVaJF120Kout01nzJC_MJvSB0");
  assert.equal(r.r2_rs256_ok.htm, "POST");
  assert.equal(r.r2_rs256_ok.htu, "https://api.example.com:8443/v2/transfers");

  assert.equal(r.r3_jti_replay.valid, false);
  assert.equal(r.r3_jti_replay.error_code, "invalid_dpop_proof");
  assert.match(r.r3_jti_replay.error, /replayed DPoP jti/);

  assert.equal(r.r4_stale_nonce.valid, false);
  assert.equal(r.r4_stale_nonce.error_code, "use_dpop_nonce");
  assert.equal(r.r4_stale_nonce.dpop_nonce, "srv-nonce-v2");
  assert.match(r.r4_stale_nonce.error, /stale|active challenge/);

  assert.equal(r.r5_dup_header.valid, true);
  assert.equal(r.r5_dup_header.error_code, null);
  assert.equal(r.r5_dup_header.jti, "jti-gw-05");

  assert.equal(r.r6_priv_leak.valid, false);
  assert.equal(r.r6_priv_leak.error_code, "invalid_dpop_proof");
  assert.match(r.r6_priv_leak.error, /private key material/);
  // The thumbprint is still the public-key RFC 7638 value.
  assert.equal(r.r6_priv_leak.jkt, "ISOSjsLSA4O8u0-D15GCgj9SFMaZGYPfiTTmSJRF2M4");

  for (const result of out.results) {
    assert.deepEqual(Object.keys(result), DOCUMENTED_RESULT_KEYS);
  }
});

test("CLI prints the JSON array contract and exits 0 for fixtures", () => {
  const gwPath = fileURLToPath(new URL("../fixtures/gateway_replay_flow.json", import.meta.url));
  const basicPath = fileURLToPath(new URL("../fixtures/basic_token_bind.json", import.meta.url));

  const stdout = execFileSync(NODE_BIN, [CLI_PATH, gwPath, basicPath], { encoding: "utf8" });
  const parsed = JSON.parse(stdout);
  assert.equal(Array.isArray(parsed), true);
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].name, "gateway_replay_flow");
  assert.equal(parsed[0].accepted, 3);
  assert.equal(parsed[0].rejected, 3);
  assert.equal(parsed[1].name, "basic_token_bind");
  assert.equal(parsed[1].valid, true);

  assert.throws(
    () => execFileSync(NODE_BIN, [CLI_PATH], { encoding: "utf8", stdio: "pipe" }),
    (err) => err.status === 2,
  );
});

// ---------------------------------------------------------------------------
// RFC 7638 thumbprint
// ---------------------------------------------------------------------------

test("computeJwkThumbprint matches the RFC 7638 appendix RSA vector", () => {
  const jwk = {
    kty: "RSA",
    n: "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjBZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw",
    e: "AQAB",
  };
  assert.equal(computeJwkThumbprint(jwk), "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs");
});

test("computeJwkThumbprint canonicalizes member order and ignores extras", () => {
  const ecShuffled = {
    use: "sig",
    kid: "cli-ec-1",
    y: "7-LVuAn4koe7GpRrqDcxBTy_9V5szU0HbhOCavZnBsc",
    x: "CSrwZ_XyzeKFMww7QW_GUjOSTg7aI9kHUjDP5yGhDDs",
    kty: "EC",
    crv: "P-256",
  };
  assert.equal(computeJwkThumbprint(ecShuffled), "ISOSjsLSA4O8u0-D15GCgj9SFMaZGYPfiTTmSJRF2M4");
  assert.equal(
    computeJwkThumbprint({ crv: "P-256", kty: "EC", x: ecShuffled.x, y: ecShuffled.y }),
    "ISOSjsLSA4O8u0-D15GCgj9SFMaZGYPfiTTmSJRF2M4",
  );

  const gw = readFixture("gateway_replay_flow.json");
  const r2Jwt = gw.requests[1].headers.find(([name]) => name.toLowerCase() === "dpop")[1];
  const r2Jwk = JSON.parse(Buffer.from(r2Jwt.split(".")[0], "base64url").toString("utf8")).jwk;
  assert.equal(computeJwkThumbprint(r2Jwk), "fD5ZKY_3zN6gehW0jaBVaJF120Kout01nzJC_MJvSB0");

  assert.throws(() => computeJwkThumbprint({ kty: "oct", k: "abc" }), /unsupported JWK kty/);
  assert.throws(() => computeJwkThumbprint({ kty: "EC", crv: "P-256", x: "aa" }), /missing required member "y"/);
});

// ---------------------------------------------------------------------------
// normalizeHtu
// ---------------------------------------------------------------------------

test("normalizeHtu applies RFC 3986 / RFC 9449 canonicalization", () => {
  assert.equal(
    normalizeHtu("HTTPS://API.Example.COM:443/v2/ledger?limit=20#summary"),
    "https://api.example.com/v2/ledger",
  );
  assert.equal(
    normalizeHtu("https://API.Example.COM:8443/v2/transfers?dry_run=1"),
    "https://api.example.com:8443/v2/transfers",
  );
  assert.equal(normalizeHtu("http://Example.com:80/orders"), "http://example.com/orders");
  assert.equal(normalizeHtu("https://example.com/a/../b/./c"), "https://example.com/b/c");
  assert.equal(normalizeHtu("https://example.com"), "https://example.com/");
  assert.equal(normalizeHtu("  https://api.example.com/v1/orders  "), "https://api.example.com/v1/orders");
  assert.equal(normalizeHtu("not a url"), null);
  assert.equal(normalizeHtu("ftp://example.com/a"), null);
  assert.equal(normalizeHtu(null), null);
  assert.equal(normalizeHtu(""), null);
});

// ---------------------------------------------------------------------------
// Freshly minted happy paths across algorithms
// ---------------------------------------------------------------------------

test("accepts a freshly minted ES256 proof with thumbprint and ath binding", () => {
  const signer = makeSigner("ES256");
  const token = "at-fresh-ec";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf(token), iat: DEFAULT_NOW - 5 } });
  const out = runSession(
    [makeRequest({ jwt, authToken: token, now: DEFAULT_NOW })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.valid, true, out.results[0]?.error);
  assert.equal(out.results[0].alg, "ES256");
  assert.equal(out.results[0].jkt, computeJwkThumbprint(signer.jwk));
  assert.equal(out.results[0].error_code, null);
});

test("accepts a freshly minted RS256 proof", () => {
  const signer = makeSigner("RS256");
  const token = "at-fresh-rsa";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf(token), iat: DEFAULT_NOW - 5 } });
  const out = runSession(
    [makeRequest({ jwt, authToken: token, now: DEFAULT_NOW })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.valid, true, out.results[0]?.error);
  assert.equal(out.results[0].alg, "RS256");
  assert.equal(out.results[0].jkt, computeJwkThumbprint(signer.jwk));
});

test("supports ES384, PS256 and EdDSA in one multi-algorithm session", () => {
  const requests = [];
  const tokens = {};
  for (const alg of ["ES384", "PS256", "EdDSA"]) {
    const signer = makeSigner(alg);
    const token = `at-${alg}`;
    const { jwt } = buildJwt(signer, { claims: { ath: athOf(token), iat: DEFAULT_NOW - 5 } });
    tokens[token] = tokenMetadata(signer.jwk, token)[token];
    requests.push(makeRequest({ id: `req-${alg}`, jwt, authToken: token, now: DEFAULT_NOW }));
  }
  const out = runSession(requests, { policy: { allowed_algs: ["ES384", "PS256", "EdDSA"] }, tokens });
  assert.equal(out.accepted, 3, JSON.stringify(out.results, null, 2));
  assert.equal(out.rejected, 0);
  assert.deepEqual(out.results.map((r) => r.alg), ["ES384", "PS256", "EdDSA"]);
});

// ---------------------------------------------------------------------------
// Signature / algorithm attacks
// ---------------------------------------------------------------------------

test("rejects a proof whose signature segment is tampered", () => {
  const signer = makeSigner("ES256");
  const { jwt } = buildJwt(signer);
  const [h, p, s] = jwt.split(".");
  const flipped = (s[0] === "A" ? "B" : "A") + s.slice(1);
  const tampered = [h, p, flipped].join(".");
  const out = runSession([makeRequest({ jwt: tampered, authToken: null })]);
  assert.equal(out.results[0].valid, false);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /signature verification failed/);
});

test("rejects a payload tamper even though the original signature is present", () => {
  const signer = makeSigner("ES256");
  const { jwt, payload } = buildJwt(signer);
  const [h, , s] = jwt.split(".");
  const evilPayload = b64urlJson({ ...payload, htu: "https://evil.example.com/steal" });
  const tampered = `${h}.${evilPayload}.${s}`;
  const out = runSession([makeRequest({ jwt: tampered, authToken: null })]);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /signature verification failed/);
});

test("hard-rejects alg none and symmetric HS256 even if allowlisted", () => {
  const noneHeader = { typ: "dpop+jwt", alg: "none", jwk: { kty: "EC", crv: "P-256", x: "a", y: "b" } };
  const noneJwt = `${b64urlJson(noneHeader)}.${b64urlJson({ jti: "none-1", htm: "GET", htu: DEFAULT_HTU, iat: DEFAULT_NOW - 10 })}.`;
  const outNone = runSession(
    [makeRequest({ jwt: noneJwt, authToken: null })],
    { policy: { allowed_algs: ["none", "ES256", "RS256"] } },
  );
  assert.equal(outNone.results[0].error_code, "invalid_dpop_proof");
  assert.match(outNone.results[0].error, /forbidden|unsupported/);

  const hsHeader = { typ: "dpop+jwt", alg: "HS256", jwk: { kty: "oct", k: "c2VjcmV0" } };
  const hsJwt = `${b64urlJson(hsHeader)}.${b64urlJson({ jti: "hs-1", htm: "GET", htu: DEFAULT_HTU, iat: DEFAULT_NOW - 10 })}.${"x".repeat(43)}`;
  const outHs = runSession(
    [makeRequest({ jwt: hsJwt, authToken: null })],
    { policy: { allowed_algs: ["HS256", "ES256"] } },
  );
  assert.equal(outHs.results[0].error_code, "invalid_dpop_proof");
});

test("rejects an algorithm outside policy.allowed_algs", () => {
  const signer = makeSigner("ES256");
  const token = "at-allow";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf(token) } });
  const out = runSession(
    [makeRequest({ jwt, authToken: token })],
    { policy: { allowed_algs: ["RS256"] }, tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /not permitted by policy/);
});

// ---------------------------------------------------------------------------
// Private key leakage
// ---------------------------------------------------------------------------

test("rejects a proof whose JWK embeds the EC private scalar d", () => {
  const signer = makeSigner("ES256");
  const token = "at-leak";
  // Sign with the real private key, but place the full private JWK (incl. d)
  // in the proof header.
  const { jwt } = buildJwt(signer, { jwk: signer.privateJwk, claims: { ath: athOf(token) } });
  const out = runSession(
    [makeRequest({ jwt, authToken: token })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.results[0].valid, false);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /private key material/);
  assert.equal(out.results[0].jkt, computeJwkThumbprint(signer.jwk));
});

test("rejects an RSA JWK embedding private parameters", () => {
  const signer = makeSigner("RS256");
  const { jwt } = buildJwt(signer, { jwk: signer.privateJwk });
  const out = runSession([makeRequest({ jwt, authToken: null })]);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /private key material/);
});

// ---------------------------------------------------------------------------
// htm / htu binding and normalization
// ---------------------------------------------------------------------------

test("binds method case-insensitively and normalizes the request URL", () => {
  const signer = makeSigner("ES256");
  const token = "at-norm";
  const { jwt } = buildJwt(signer, {
    claims: { htm: "get", htu: DEFAULT_HTU, ath: athOf(token) },
  });
  const out = runSession(
    [makeRequest({
      jwt,
      authToken: token,
      method: "GET",
      url: "HTTPS://API.Example.COM:443/v1/things?token=abc#fragment",
    })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.valid, true, out.results[0]?.error);
  assert.equal(out.results[0].htm, "get");
  assert.equal(out.results[0].htu, DEFAULT_HTU);
});

test("rejects htu mismatch", () => {
  const signer = makeSigner("ES256");
  const { jwt } = buildJwt(signer, { claims: { htu: "https://api.example.com/v1/other" } });
  const out = runSession([makeRequest({ jwt, authToken: null })]);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /target URI mismatch/);
});

test("rejects htm mismatch", () => {
  const signer = makeSigner("ES256");
  const { jwt } = buildJwt(signer, { claims: { htm: "POST" } });
  const out = runSession([makeRequest({ jwt, method: "GET", authToken: null })]);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /HTTP method mismatch/);
});

// ---------------------------------------------------------------------------
// iat freshness window
// ---------------------------------------------------------------------------

test("enforces max_age plus clock_skew on iat", () => {
  const signer = makeSigner("ES256");
  const stale = buildJwt(signer, { claims: { iat: DEFAULT_NOW - 400 } });
  const staleOut = runSession([makeRequest({ jwt: stale.jwt, now: DEFAULT_NOW, authToken: null })]);
  assert.equal(staleOut.results[0].error_code, "invalid_dpop_proof");
  assert.match(staleOut.results[0].error, /too old/);

  const boundary = buildJwt(signer, { claims: { iat: DEFAULT_NOW - 360 } });
  const boundaryOut = runSession(
    [makeRequest({ jwt: boundary.jwt, now: DEFAULT_NOW, authToken: null })],
    { policy: { max_age: 300, clock_skew: 60 } },
  );
  assert.equal(boundaryOut.results[0].valid, true, boundaryOut.results[0]?.error);
  assert.equal(boundaryOut.valid, true);

  const future = buildJwt(signer, { claims: { iat: DEFAULT_NOW + 120 } });
  const futureOut = runSession([makeRequest({ jwt: future.jwt, now: DEFAULT_NOW, authToken: null })]);
  assert.equal(futureOut.results[0].error_code, "invalid_dpop_proof");
  assert.match(futureOut.results[0].error, /future/);
});

// ---------------------------------------------------------------------------
// jti replay window across session state
// ---------------------------------------------------------------------------

test("detects jti replay inside jti_ttl and permits reuse after expiry", () => {
  const signer = makeSigner("ES256");
  const token = "at-replay";
  const tokens = tokenMetadata(signer.jwk, token);
  const sameJti = "jti-replay-window-1";

  const first = buildJwt(signer, { claims: { jti: sameJti, iat: 1700000095, ath: athOf(token) } });
  const second = buildJwt(signer, { claims: { jti: sameJti, iat: 1700000195, ath: athOf(token) } });
  const third = buildJwt(signer, { claims: { jti: sameJti, iat: 1700000396, ath: athOf(token) } });

  const out = runSession(
    [
      makeRequest({ id: "r1", jwt: first.jwt, now: 1700000100, authToken: token }),
      makeRequest({ id: "r2", jwt: second.jwt, now: 1700000200, authToken: token }),
      makeRequest({ id: "r3", jwt: third.jwt, now: 1700000401, authToken: token }),
    ],
    { policy: { jti_ttl: 300 }, tokens },
  );

  assert.equal(out.results[0].valid, true);
  assert.equal(out.results[1].valid, false);
  assert.equal(out.results[1].error_code, "invalid_dpop_proof");
  assert.match(out.results[1].error, /replayed DPoP jti/);
  assert.equal(out.results[2].valid, true, out.results[2]?.error);
  assert.equal(out.accepted, 2);
  assert.equal(out.rejected, 1);
  assert.equal(out.valid, false);
});

// ---------------------------------------------------------------------------
// Nonce challenge state and rotation
// ---------------------------------------------------------------------------

test("enforces require_nonce and follows challenge rotation via rotate_nonce", () => {
  const signer = makeSigner("ES256");
  const token = "at-nonce";
  const tokens = tokenMetadata(signer.jwk, token);
  const policy = { require_nonce: true, nonces: ["srv-nonce-init"], jti_ttl: 300 };

  const r1 = buildJwt(signer, { claims: { jti: "n1", nonce: "srv-nonce-init", iat: 1700000095, ath: athOf(token) } });
  const r2 = buildJwt(signer, { claims: { jti: "n2", nonce: "srv-nonce-init", iat: 1700000105, ath: athOf(token) } });
  const r3 = buildJwt(signer, { claims: { jti: "n3", nonce: "srv-nonce-v2", iat: 1700000115, ath: athOf(token) } });
  const r4 = buildJwt(signer, { claims: { jti: "n4", iat: 1700000125, ath: athOf(token) } });

  const out = runSession(
    [
      makeRequest({ id: "n1", jwt: r1.jwt, now: 1700000100, authToken: token }),
      makeRequest({ id: "n2", jwt: r2.jwt, now: 1700000110, authToken: token, rotate_nonce: "srv-nonce-v2" }),
      makeRequest({ id: "n3", jwt: r3.jwt, now: 1700000120, authToken: token }),
      makeRequest({ id: "n4", jwt: r4.jwt, now: 1700000130, authToken: token }),
    ],
    { policy, tokens },
  );
  const r = byId(out);

  assert.equal(r.n1.valid, true, r.n1?.error);
  assert.equal(r.n2.valid, false);
  assert.equal(r.n2.error_code, "use_dpop_nonce");
  assert.equal(r.n2.dpop_nonce, "srv-nonce-v2");
  assert.equal(r.n3.valid, true, r.n3?.error);
  assert.equal(r.n4.valid, false);
  assert.equal(r.n4.error_code, "use_dpop_nonce");
  assert.equal(r.n4.dpop_nonce, "srv-nonce-v2");
  assert.equal(out.accepted, 2);
  assert.equal(out.rejected, 2);
});

test("does not enforce nonce when require_nonce is false", () => {
  const signer = makeSigner("ES256");
  const { jwt } = buildJwt(signer, { claims: { nonce: "anything-goes" } });
  const out = runSession([makeRequest({ jwt, authToken: null })], { policy: { require_nonce: false } });
  assert.equal(out.valid, true, out.results[0]?.error);
});

// ---------------------------------------------------------------------------
// Duplicate / alternate header representations
// ---------------------------------------------------------------------------

test("tolerates two identical DPoP header lines (case-insensitive names)", () => {
  const signer = makeSigner("ES256");
  const token = "at-dup";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf(token) } });
  const headers = [
    ["Authorization", `DPoP ${token}`],
    ["DPoP", jwt],
    ["dpop", jwt],
  ];
  const out = runSession(
    [makeRequest({ id: "dup-ok", jwt, authToken: token, headers })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.valid, true, out.results[0]?.error);
});

test("rejects conflicting DPoP header values", () => {
  const a = buildJwt(makeSigner("ES256"));
  const b = buildJwt(makeSigner("ES256"));
  const headers = [
    ["Authorization", "DPoP tok-1"],
    ["DPoP", a.jwt],
    ["dpop", b.jwt],
  ];
  const out = runSession([makeRequest({ id: "dup-conflict", headers })]);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /conflicting DPoP/);
});

test("accepts object-form headers", () => {
  const signer = makeSigner("ES256");
  const token = "at-object";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf(token) } });
  const headers = { Authorization: `DPoP ${token}`, DPoP: jwt };
  const out = runSession(
    [makeRequest({ jwt, authToken: token, headers })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.valid, true, out.results[0]?.error);
});

// ---------------------------------------------------------------------------
// Access token metadata and binding
// ---------------------------------------------------------------------------

test("maps token metadata failures to invalid_token", () => {
  const signer = makeSigner("ES256");

  // cnf.jkt mismatch
  const mismatchToken = "at-mismatch";
  const mismatch = buildJwt(signer, { claims: { ath: athOf(mismatchToken) } });
  const mismatchOut = runSession(
    [makeRequest({ id: "cnf", jwt: mismatch.jwt, authToken: mismatchToken })],
    { tokens: tokenMetadata(signer.jwk, mismatchToken, { cnf: { jkt: "not-the-right-thumbprint" } }) },
  );
  assert.equal(mismatchOut.results[0].error_code, "invalid_token");
  assert.match(mismatchOut.results[0].error, /cnf.jkt/);

  // unknown token
  const unknown = buildJwt(signer);
  const unknownOut = runSession([makeRequest({ id: "unknown", jwt: unknown.jwt, authToken: "ghost-token" })]);
  assert.equal(unknownOut.results[0].error_code, "invalid_token");
  assert.match(unknownOut.results[0].error, /not registered/);

  // inactive token
  const inactiveToken = "at-inactive";
  const inactive = buildJwt(signer, { claims: { ath: athOf(inactiveToken) } });
  const inactiveOut = runSession(
    [makeRequest({ id: "inactive", jwt: inactive.jwt, authToken: inactiveToken })],
    { tokens: tokenMetadata(signer.jwk, inactiveToken, { active: false }) },
  );
  assert.equal(inactiveOut.results[0].error_code, "invalid_token");
  assert.match(inactiveOut.results[0].error, /inactive/);

  // expired token
  const expToken = "at-expired";
  const expired = buildJwt(signer, { claims: { ath: athOf(expToken) } });
  const expiredOut = runSession(
    [makeRequest({ id: "expired", jwt: expired.jwt, authToken: expToken, now: DEFAULT_NOW })],
    { tokens: tokenMetadata(signer.jwk, expToken, { exp: DEFAULT_NOW - 120 }) },
  );
  assert.equal(expiredOut.results[0].error_code, "invalid_token");
  assert.match(expiredOut.results[0].error, /expired/);

  // token not yet valid
  const nbfToken = "at-nbf";
  const nbf = buildJwt(signer, { claims: { ath: athOf(nbfToken) } });
  const nbfOut = runSession(
    [makeRequest({ id: "nbf", jwt: nbf.jwt, authToken: nbfToken, now: DEFAULT_NOW })],
    { tokens: tokenMetadata(signer.jwk, nbfToken, { nbf: DEFAULT_NOW + 120 }) },
  );
  assert.equal(nbfOut.results[0].error_code, "invalid_token");
  assert.match(nbfOut.results[0].error, /not yet valid/);
});

test("rejects an ath claim that does not hash the presented token", () => {
  const signer = makeSigner("ES256");
  const token = "at-ath";
  const { jwt } = buildJwt(signer, { claims: { ath: athOf("a-different-access-token") } });
  const out = runSession(
    [makeRequest({ jwt, authToken: token })],
    { tokens: tokenMetadata(signer.jwk, token) },
  );
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
  assert.match(out.results[0].error, /ath/);
});

// ---------------------------------------------------------------------------
// Session-level contract
// ---------------------------------------------------------------------------

test("empty request session is invalid with zero counts", () => {
  const out = evaluateSession({ name: "empty", requests: [] });
  assert.equal(out.valid, false);
  assert.equal(out.accepted, 0);
  assert.equal(out.rejected, 0);
  assert.deepEqual(out.results, []);
});

test("malformed request objects do not crash the session", () => {
  const out = evaluateSession({ name: "weird", requests: [null, {}, { id: "ok-ish" }] });
  assert.equal(out.results.length, 3);
  assert.ok(out.results.every((r) => typeof r.error === "string"));
});

