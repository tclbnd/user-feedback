import crypto from "node:crypto";

function decodeJsonSegment(seg) {
  return JSON.parse(Buffer.from(seg, "base64url").toString("utf8"));
}

export function computeJwkThumbprint(jwk) {
  return crypto.createHash("sha256").update(JSON.stringify(jwk), "utf8").digest("base64url");
}

export function normalizeHtu(rawUrl) {
  return String(rawUrl || "");
}

function findHeader(headers, target) {
  const lower = target.toLowerCase();
  if (Array.isArray(headers)) {
    const row = headers.find(([k]) => String(k).toLowerCase() === lower);
    return row ? String(row[1]).trim() : null;
  }
  if (headers && typeof headers === "object") {
    for (const [k, v] of Object.entries(headers)) {
      if (k.toLowerCase() === lower) return String(Array.isArray(v) ? v[0] : v).trim();
    }
  }
  return null;
}

export function evaluateSession(spec, fallbackName = "session") {
  const name = spec?.name || fallbackName;
  const tokens = spec?.tokens || {};
  const results = [];

  for (let i = 0; i < (spec?.requests || []).length; i++) {
    const req = spec.requests[i] || {};
    const id = req.id || `req_${i + 1}`;
    const dpop = findHeader(req.headers, "dpop");
    if (!dpop) {
      results.push({
        id,
        valid: false,
        jkt: null,
        alg: null,
        htm: null,
        htu: null,
        jti: null,
        error_code: "invalid_dpop_proof",
        dpop_nonce: null,
        error: "missing DPoP header",
      });
      continue;
    }

    const parts = dpop.split(".");
    if (parts.length !== 3) {
      results.push({
        id,
        valid: false,
        jkt: null,
        alg: null,
        htm: null,
        htu: null,
        jti: null,
        error_code: "invalid_dpop_proof",
        dpop_nonce: null,
        error: "malformed JWT",
      });
      continue;
    }

    let header;
    let payload;
    try {
      header = decodeJsonSegment(parts[0]);
      payload = decodeJsonSegment(parts[1]);
    } catch {
      results.push({
        id,
        valid: false,
        jkt: null,
        alg: null,
        htm: null,
        htu: null,
        jti: null,
        error_code: "invalid_dpop_proof",
        dpop_nonce: null,
        error: "unable to decode JWT",
      });
      continue;
    }

    const jkt = header?.jwk ? computeJwkThumbprint(header.jwk) : null;
    const htm = payload?.htm ?? null;
    const htu = normalizeHtu(payload?.htu);
    const jti = payload?.jti ?? null;
    const alg = header?.alg ?? null;

    if (htm !== req.method || htu !== normalizeHtu(req.url)) {
      results.push({
        id,
        valid: false,
        jkt,
        alg,
        htm,
        htu,
        jti,
        error_code: "invalid_dpop_proof",
        dpop_nonce: null,
        error: "request method or target URL mismatch",
      });
      continue;
    }

    const auth = findHeader(req.headers, "authorization");
    if (auth) {
      const tokenVal = auth.split(/\s+/)[1];
      const meta = tokens[tokenVal];
      if (!meta || (meta.cnf?.jkt && meta.cnf.jkt !== jkt)) {
        results.push({
          id,
          valid: false,
          jkt,
          alg,
          htm,
          htu,
          jti,
          error_code: "invalid_token",
          dpop_nonce: null,
          error: "token binding mismatch",
        });
        continue;
      }
    }

    results.push({
      id,
      valid: true,
      jkt,
      alg,
      htm,
      htu,
      jti,
      error_code: null,
      dpop_nonce: null,
      error: null,
    });
  }

  const accepted = results.filter((r) => r.valid).length;
  const rejected = results.length - accepted;
  return { name, valid: results.length > 0 && rejected === 0, accepted, rejected, results };
}
