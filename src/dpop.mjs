import crypto from "node:crypto";

/**
 * dpopgate — zero-dependency RFC 9449 (DPoP) + RFC 7638 (JWK Thumbprint)
 * verification engine for Node.js (ESM).
 *
 * The engine evaluates an ordered session of gateway requests.  Per session it
 * keeps the state required by the protections that span requests:
 *   - a jti replay cache bounded by policy.jti_ttl,
 *   - the currently active DPoP nonce challenge (seeded from policy.nonces and
 *     advanced by per-request `rotate_nonce` events).
 * Every request is fully verified: JWT structure, `typ`/`alg` policy, absence
 * of private key material in the proof JWK, asymmetric signature, RFC 7638
 * key thumbprint, normalized htm/htu binding, iat freshness, jti replay
 * window, nonce challenge rotation, access-token metadata/CNF binding and the
 * `ath` token hash binding.
 */

// ---------------------------------------------------------------------------
// RFC 7638 — JSON Web Key Thumbprint
// ---------------------------------------------------------------------------

/**
 * Required JWK members per key type that participate in the RFC 7638
 * canonical thumbprint (extra members such as kid/use/alg are ignored).
 */
const THUMBPRINT_MEMBERS = {
  EC: ["crv", "kty", "x", "y"],
  RSA: ["e", "kty", "n"],
  OKP: ["crv", "kty", "x"],
};

/** JWK member names that would expose private key material. */
const PRIVATE_JWK_FIELDS = new Set(["d", "p", "q", "dp", "dq", "qi"]);

/**
 * Compute the RFC 7638 thumbprint of a public JWK: build the canonical JSON
 * object containing only the required members, ordered by member name
 * (lexicographic), serialize with no insignificant whitespace, SHA-256 hash
 * and encode as unpadded base64url.
 *
 * @param {object} jwk parsed JSON Web Key
 * @returns {string} base64url-encoded SHA-256 thumbprint
 */
export function computeJwkThumbprint(jwk) {
  if (!jwk || typeof jwk !== "object" || Array.isArray(jwk)) {
    throw new TypeError("computeJwkThumbprint: jwk must be a JWK object");
  }
  const members = THUMBPRINT_MEMBERS[jwk.kty];
  if (!members) {
    throw new Error(`computeJwkThumbprint: unsupported JWK kty "${String(jwk.kty)}"`);
  }
  for (const member of members) {
    if (typeof jwk[member] !== "string" || jwk[member].length === 0) {
      throw new Error(`computeJwkThumbprint: JWK (${jwk.kty}) is missing required member "${member}"`);
    }
  }
  const canonical = {};
  for (const member of [...members].sort()) {
    canonical[member] = jwk[member];
  }
  return crypto
    .createHash("sha256")
    .update(JSON.stringify(canonical), "utf8")
    .digest("base64url");
}

// ---------------------------------------------------------------------------
// RFC 9449 / RFC 3986 — target URI normalization for the `htu` claim
// ---------------------------------------------------------------------------

/**
 * Normalize an HTTP(S) target URI for DPoP `htu` comparison.
 *
 * The returned canonical form:
 *   - lower-cases the scheme and host (RFC 3986 §6.2.2.1),
 *   - removes the default port for the scheme (443 for https, 80 for http),
 *   - keeps non-default ports (they are part of the authority),
 *   - resolves `.`/`..` path segments (WHATWG URL),
 *   - drops the query component and fragment (DPoP htu binds the target URI
 *     without query/fragment per RFC 9449),
 *   - never adds or removes a trailing slash otherwise.
 *
 * @param {string} rawUrl
 * @returns {string|null} canonical URI, or null when the input is not a
 *                        parseable http(s) URI
 */
export function normalizeHtu(rawUrl) {
  if (typeof rawUrl !== "string") return null;
  const input = rawUrl.trim();
  if (!input) return null;

  let url;
  try {
    url = new URL(input);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;

  const host = url.hostname.toLowerCase();
  if (!host) return null;

  const defaultPort = url.protocol === "https:" ? "443" : "80";
  const port = url.port ? String(url.port) : "";
  const portPart = port && port !== defaultPort ? `:${port}` : "";

  let path = url.pathname;
  if (!path) path = "/";

  return `${url.protocol}//${host}${portPart}${path}`;
}

// ---------------------------------------------------------------------------
// Header extraction
// ---------------------------------------------------------------------------

/**
 * Collect every header value for `targetName` (case-insensitive) from either
 * the array-of-pairs representation used by the fixtures or a plain object
 * (whose values may be strings or arrays).  Also tolerates `{ name, value }`
 * row objects.
 */
function collectHeaderValues(headers, targetName) {
  const lower = String(targetName).toLowerCase();
  const values = [];

  const pushValue = (value) => {
    if (value === null || value === undefined) return;
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item !== null && item !== undefined) values.push(String(item).trim());
      }
    } else {
      values.push(String(value).trim());
    }
  };

  if (Array.isArray(headers)) {
    for (const row of headers) {
      if (Array.isArray(row)) {
        if (row.length >= 2 && String(row[0]).toLowerCase() === lower) {
          pushValue(row[1]);
        }
      } else if (row && typeof row === "object") {
        const name = row.name ?? row.key ?? row["header"];
        if (name !== undefined && String(name).toLowerCase() === lower) {
          pushValue(row.value ?? row.val);
        }
      }
    }
  } else if (headers && typeof headers === "object") {
    for (const [name, value] of Object.entries(headers)) {
      if (name.toLowerCase() === lower) pushValue(value);
    }
  }

  return values.filter((value) => value.length > 0);
}

function parseAuthorization(headerValue) {
  const raw = String(headerValue || "").trim();
  // RFC 7235 auth-scheme token followed by whitespace and credentials.
  const match = /^([!#$%&'*+.^_`|~0-9A-Za-z-]+)[ \t]+([\s\S]+)$/.exec(raw);
  if (!match) return { scheme: null, token: raw };
  return { scheme: match[1], token: match[2].trim() };
}

// ---------------------------------------------------------------------------
// JWS signature verification (asymmetric algorithms only)
// ---------------------------------------------------------------------------

/**
 * Supported DPoP signature algorithms and how Node's crypto should verify
 * them.  ES* signatures are the JWS raw R||S (IEEE P1363) encoding; RS* use
 * RSASSA-PKCS1-v1_5; PS* use RSASSA-PSS; EdDSA uses the native Ed25519/448
 * verification path.
 */
const ALGORITHMS = {
  ES256: { hash: "sha256", kty: "EC", crv: "P-256", dsaEncoding: "ieee-p1363", signatureLength: 64 },
  ES384: { hash: "sha384", kty: "EC", crv: "P-384", dsaEncoding: "ieee-p1363", signatureLength: 96 },
  ES512: { hash: "sha512", kty: "EC", crv: "P-521", dsaEncoding: "ieee-p1363", signatureLength: 132 },
  RS256: { hash: "sha256", kty: "RSA", padding: "pkcs1" },
  RS384: { hash: "sha384", kty: "RSA", padding: "pkcs1" },
  RS512: { hash: "sha512", kty: "RSA", padding: "pkcs1" },
  PS256: { hash: "sha256", kty: "RSA", padding: "pss" },
  PS384: { hash: "sha384", kty: "RSA", padding: "pss" },
  PS512: { hash: "sha512", kty: "RSA", padding: "pss" },
  EdDSA: { kty: "OKP", crv: "Ed25519", eddsa: true },
};

function jwkContainsPrivateMaterial(jwk) {
  return Object.keys(jwk).some((member) => PRIVATE_JWK_FIELDS.has(member));
}

/**
 * Verify a JWS signature over `signingInput` (the base64url header.payload
 * string) using the public key carried by the proof header JWK.
 * Returns `false` for any mismatch or unsupported/malformed key.
 */
function verifyJwsSignature(alg, jwk, signingInput, signature) {
  const conf = ALGORITHMS[alg];
  if (!conf) return false;
  if (jwk.kty !== conf.kty) return false;
  if (conf.crv && jwk.crv !== conf.crv) return false;
  if (conf.signatureLength && signature.length !== conf.signatureLength) return false;

  let publicKey;
  try {
    publicKey = crypto.createPublicKey({ key: jwk, format: "jwk" });
  } catch {
    return false;
  }

  const data = Buffer.from(signingInput, "utf8");

  try {
    if (conf.eddsa) {
      return crypto.verify(null, data, publicKey, signature);
    }

    const verifier = crypto.createVerify(conf.hash);
    verifier.update(data);

    let keyOption = publicKey;
    if (conf.dsaEncoding) {
      keyOption = { key: publicKey, dsaEncoding: conf.dsaEncoding };
    } else if (conf.padding === "pss") {
      keyOption = {
        key: publicKey,
        padding: crypto.constants.RSA_PKCS1_PSS_PADDING,
        saltLength: crypto.constants.RSA_PSS_SALTLEN_DIGEST,
      };
    }
    return verifier.verify(keyOption, signature);
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// Policy / clock helpers
// ---------------------------------------------------------------------------

function resolvePolicy(input) {
  const policy = input && typeof input === "object" ? input : {};
  const numberOr = (value, fallback) => {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  };

  const maxAge = numberOr(policy.max_age, 300);
  const clockSkew = numberOr(policy.clock_skew, 60);
  const jtiTtl = Number.isFinite(Number(policy.jti_ttl))
    ? Number(policy.jti_ttl)
    : maxAge + clockSkew;

  const allowedAlgs =
    Array.isArray(policy.allowed_algs) && policy.allowed_algs.length > 0
      ? policy.allowed_algs.map((alg) => String(alg))
      : ["ES256", "RS256"];

  const nonces = Array.isArray(policy.nonces)
    ? policy.nonces.map((nonce) => String(nonce)).filter((nonce) => nonce.length > 0)
    : [];

  return {
    allowedAlgs,
    maxAge,
    clockSkew,
    jtiTtl,
    requireNonce: policy.require_nonce === true,
    nonces,
  };
}

function resolveNow(req, sessionNow) {
  const candidate = req?.now ?? sessionNow;
  const n = Number(candidate);
  return Number.isFinite(n) ? n : Math.floor(Date.now() / 1000);
}

function athForToken(token) {
  return crypto.createHash("sha256").update(Buffer.from(token, "ascii")).digest("base64url");
}

// ---------------------------------------------------------------------------
// Per-request evaluation (mutates the session state: jti cache + nonce)
// ---------------------------------------------------------------------------

const ERROR_CODES = new Set(["invalid_dpop_proof", "invalid_token", "use_dpop_nonce", "invalid_request"]);

function evaluateRequest(req, id, state) {
  const { policy, tokens, jtiStore } = state;
  const now = resolveNow(req, state.sessionNow);

  const base = {
    id,
    valid: false,
    jkt: null,
    alg: null,
    htm: null,
    htu: null,
    jti: null,
    error_code: null,
    dpop_nonce: null,
    error: null,
  };

  const reject = (errorCode, error, extra = {}) => {
    if (!ERROR_CODES.has(errorCode)) errorCode = "invalid_dpop_proof";
    return { ...base, ...extra, valid: false, error_code: errorCode, error: String(error) };
  };

  try {
    // A per-request rotate_nonce announces that the gateway switched the
    // active challenge before this request arrived.
    if (typeof req?.rotate_nonce === "string" && req.rotate_nonce.trim() !== "") {
      state.activeNonce = req.rotate_nonce.trim();
    }

    // 1) Extract the DPoP header(s).  Duplicate field lines are tolerated
    //    only when every carried proof is byte-identical; conflicting values
    //    make the request ambiguous and are rejected.
    const dpopValues = collectHeaderValues(req?.headers, "dpop");
    if (dpopValues.length === 0) {
      return reject("invalid_dpop_proof", "missing DPoP header");
    }
    const distinctDpop = [...new Set(dpopValues)];
    if (distinctDpop.length > 1) {
      return reject("invalid_dpop_proof", "multiple conflicting DPoP header values");
    }
    const dpop = distinctDpop[0];

    // 2) JWT shape and segment decoding.  The signature segment may be empty
    //    for an unsecured ("none") token; the algorithm policy gate below is
    //    what rejects it.
    const parts = dpop.split(".");
    if (parts.length !== 3) {
      return reject("invalid_dpop_proof", "malformed DPoP JWT: expected exactly three base64url segments");
    }

    let header;
    let payload;
    try {
      header = JSON.parse(Buffer.from(parts[0], "base64url").toString("utf8"));
      payload = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
    } catch {
      return reject("invalid_dpop_proof", "unable to decode DPoP JWT header or payload");
    }
    if (!header || typeof header !== "object" || Array.isArray(header) ||
        !payload || typeof payload !== "object" || Array.isArray(payload)) {
      return reject("invalid_dpop_proof", "DPoP JWT header and payload must be JSON objects");
    }

    const alg = typeof header.alg === "string" && header.alg.length > 0 ? header.alg : null;
    const jwk = header.jwk;
    const htm = payload.htm ?? null;
    const htu = normalizeHtu(payload.htu);
    const jti = typeof payload.jti === "string" && payload.jti.length > 0 ? payload.jti : null;

    base.alg = alg;
    base.htm = htm;
    base.htu = htu;
    base.jti = jti;

    // 3) Header / algorithm / key policy.
    if (header.typ !== "dpop+jwt") {
      return reject("invalid_dpop_proof", `unsupported DPoP JWT typ ${JSON.stringify(header.typ)} (expected "dpop+jwt")`);
    }
    if (!alg) {
      return reject("invalid_dpop_proof", "DPoP JWT header is missing the alg parameter");
    }
    if (alg === "none" || /^HS\d+$/.test(alg) || !ALGORITHMS[alg]) {
      return reject("invalid_dpop_proof", `unsupported or forbidden DPoP signature algorithm "${alg}"`);
    }
    if (!policy.allowedAlgs.includes(alg)) {
      return reject("invalid_dpop_proof", `algorithm "${alg}" is not permitted by policy.allowed_algs`);
    }
    if (!jwk || typeof jwk !== "object" || Array.isArray(jwk)) {
      return reject("invalid_dpop_proof", "DPoP JWT header is missing the public JWK (jwk) parameter");
    }

    // RFC 7638 thumbprint of the public key (canonical subset, order-free).
    let jkt = null;
    try {
      jkt = computeJwkThumbprint(jwk);
    } catch (err) {
      return reject("invalid_dpop_proof", `DPoP proof JWK is invalid: ${err.message}`);
    }
    base.jkt = jkt;

    // A DPoP proof must carry the client's PUBLIC key.  Presence of any
    // private parameter (EC `d`, RSA `d/p/q/dp/dq/qi`, OKP `d`) means the
    // signer leaked private key material into the proof header.
    if (jwkContainsPrivateMaterial(jwk)) {
      return reject("invalid_dpop_proof", "DPoP proof JWK must not contain private key material");
    }
    if (typeof jwk.alg === "string" && jwk.alg !== alg) {
      return reject("invalid_dpop_proof", `JWK alg "${jwk.alg}" disagrees with JWT alg "${alg}"`);
    }

    // 4) Verify the asymmetric signature over header.payload.
    const signingInput = `${parts[0]}.${parts[1]}`;
    const signature = Buffer.from(parts[2], "base64url");
    const signatureValid = verifyJwsSignature(alg, jwk, signingInput, signature);
    if (!signatureValid) {
      return reject("invalid_dpop_proof", `DPoP signature verification failed for algorithm ${alg}`);
    }

    // 5) Required DPoP claims (RFC 9449 §4.2).
    if (!jti) {
      return reject("invalid_dpop_proof", "DPoP proof is missing the required jti claim");
    }
    if (typeof htm !== "string" || htm.length === 0) {
      return reject("invalid_dpop_proof", "DPoP proof is missing the required htm claim");
    }
    if (!htu) {
      return reject("invalid_dpop_proof", "DPoP htu claim is not a valid http(s) target URI");
    }

    // 6) HTTP method binding (methods are compared case-insensitively).
    const requestMethod = typeof req?.method === "string" ? req.method : "";
    if (htm.toUpperCase() !== requestMethod.toUpperCase()) {
      return reject("invalid_dpop_proof", `HTTP method mismatch: proof htm "${htm}" does not match request method "${requestMethod}"`);
    }

    // 7) Target URI binding after RFC 3986-style normalization on both sides.
    const requestHtu = normalizeHtu(req?.url);
    if (!requestHtu || htu !== requestHtu) {
      return reject(
        "invalid_dpop_proof",
        `target URI mismatch: normalized proof htu "${htu}" does not match normalized request URL "${requestHtu ?? String(req?.url ?? "")}"`,
      );
    }

    // 8) Proof freshness window (iat vs gateway clock with skew tolerance).
    if (Number.isFinite(Number(payload.iat))) {
      const iat = Number(payload.iat);
      const age = now - iat;
      const maxSkewAge = policy.maxAge + policy.clockSkew;
      if (age > maxSkewAge) {
        return reject("invalid_dpop_proof", `DPoP proof iat is too old: age ${age}s exceeds max_age+clock_skew ${maxSkewAge}s`);
      }
      if (age < -policy.clockSkew) {
        return reject("invalid_dpop_proof", `DPoP proof iat is too far in the future: ${-age}s beyond clock_skew ${policy.clockSkew}s`);
      }
    }

    // 9) jti replay protection across the ordered session.  A jti first seen
    //    inside its TTL window is a replay; expired entries may be reused.
    const previous = jtiStore.get(jti);
    if (previous && previous.expiry > now) {
      return reject(
        "invalid_dpop_proof",
        `replayed DPoP jti "${jti}" already accepted at session time ${previous.firstNow} (jti_ttl=${policy.jtiTtl}s)`,
      );
    }
    if (previous) jtiStore.delete(jti);

    // 10) Server nonce challenge enforcement and rotation.
    if (policy.requireNonce) {
      const proofNonce = typeof payload.nonce === "string" && payload.nonce.length > 0 ? payload.nonce : null;
      const challenge = state.activeNonce;
      if (!proofNonce || proofNonce !== challenge) {
        return reject(
          "use_dpop_nonce",
          proofNonce
            ? `DPoP nonce "${proofNonce}" is not the active challenge "${challenge ?? ""}"; a fresh nonce is required`
            : `DPoP proof is missing the required nonce; active challenge is "${challenge ?? ""}"`,
          { dpop_nonce: challenge ?? null },
        );
      }
    }

    // 11) Access-token presentation and DPoP binding.
    const authorizationValues = collectHeaderValues(req?.headers, "authorization");
    if (authorizationValues.length > 0) {
      const { token } = parseAuthorization(authorizationValues[0]);
      if (!token) {
        return reject("invalid_token", "malformed Authorization header: no access token credential");
      }

      const meta = tokens[token];
      if (!meta || typeof meta !== "object") {
        return reject("invalid_token", "presented access token is not registered in the session token metadata");
      }
      if (meta.active === false) {
        return reject("invalid_token", "presented access token is inactive");
      }

      if (Number.isFinite(Number(meta.nbf)) && now + policy.clockSkew < Number(meta.nbf)) {
        return reject("invalid_token", "presented access token is not yet valid (nbf claim in the future)");
      }
      if (Number.isFinite(Number(meta.exp)) && now - policy.clockSkew > Number(meta.exp)) {
        return reject("invalid_token", "presented access token has expired (exp claim passed)");
      }

      // RFC 9449 token binding: the token's cnf.jkt must equal the RFC 7638
      // thumbprint of the key that signed the DPoP proof.
      if (meta.cnf && typeof meta.cnf === "object" && meta.cnf.jkt !== undefined && meta.cnf.jkt !== null) {
        if (String(meta.cnf.jkt) !== jkt) {
          return reject("invalid_token", "access token cnf.jkt does not match the DPoP proof key thumbprint");
        }
      }

      // `ath` binds the proof to the exact access token: base64url(SHA-256(token ASCII)).
      if (payload.ath !== undefined && payload.ath !== null) {
        if (typeof payload.ath !== "string" || payload.ath.length === 0) {
          return reject("invalid_dpop_proof", "DPoP ath claim is malformed");
        }
        const expectedAth = athForToken(token);
        if (payload.ath !== expectedAth) {
          return reject("invalid_dpop_proof", "DPoP ath does not match the SHA-256 hash of the presented access token");
        }
      }
    }

    // All protections passed: remember the jti so later identical proofs are
    // detected as replays, then accept the request.
    jtiStore.set(jti, { firstNow: now, expiry: now + policy.jtiTtl, jkt });

    return {
      ...base,
      valid: true,
      error_code: null,
      dpop_nonce: null,
      error: null,
    };
  } catch (err) {
    return reject("invalid_dpop_proof", `DPoP verification raised an unexpected error: ${err?.message || String(err)}`);
  }
}

// ---------------------------------------------------------------------------
// Session entry point
// ---------------------------------------------------------------------------

/**
 * Evaluate every request in a session spec in arrival order, maintaining the
 * cross-request replay cache and nonce challenge state.
 *
 * @param {object} spec session JSON (name, policy, tokens, requests)
 * @param {string} [fallbackName] name used when spec.name is absent
 * @returns {{name:string, valid:boolean, accepted:number, rejected:number, results:object[]}}
 */
export function evaluateSession(spec, fallbackName = "session") {
  const name = spec?.name || fallbackName;
  const requests = Array.isArray(spec?.requests) ? spec.requests : [];
  const policy = resolvePolicy(spec?.policy);
  const tokens =
    spec?.tokens && typeof spec.tokens === "object" && !Array.isArray(spec.tokens) ? spec.tokens : {};

  const state = {
    policy,
    tokens,
    sessionNow: spec?.now,
    jtiStore: new Map(),
    activeNonce: policy.nonces.length > 0 ? policy.nonces[0] : null,
  };

  const results = requests.map((request, index) => {
    const id = request?.id || `req_${index + 1}`;
    return evaluateRequest(request && typeof request === "object" ? request : {}, id, state);
  });

  const accepted = results.filter((result) => result.valid).length;
  const rejected = results.length - accepted;

  return {
    name,
    valid: results.length > 0 && rejected === 0,
    accepted,
    rejected,
    results,
  };
}

