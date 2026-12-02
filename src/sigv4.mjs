import crypto from "node:crypto";

export class SigV4Error extends Error {
  constructor(msg) { super(msg); this.name = "SigV4Error"; }
}

const sha256Hex = (s) => crypto.createHash("sha256").update(s).digest("hex");
const hmacBuf = (key, data) => crypto.createHmac("sha256", key).update(data, "utf8").digest();

export function verifySigV4(input) {
  const name = input.name || "case";
  try {
    const req = input.request;
    const method = String(req.method || "GET").toUpperCase();
    const u = new URL(req.url, "https://localhost");
    const headers = {};
    for (const [k, v] of Array.isArray(req.headers) ? req.headers : Object.entries(req.headers || {})) {
      headers[String(k).toLowerCase()] = String(v).trim();
    }
    const auth = headers["authorization"];
    if (!auth || !auth.startsWith("AWS4-HMAC-SHA256 ")) throw new SigV4Error("Missing Authorization header");
    const parts = {};
    for (const seg of auth.slice("AWS4-HMAC-SHA256 ".length).split(",")) {
      const [k, v] = seg.trim().split("=");
      parts[k] = v;
    }
    const [accessKey, dateStamp, region, service, term] = parts.Credential.split("/");
    const scope = `${dateStamp}/${region}/${service}/${term}`;
    const secret = input.credentials?.[accessKey];
    if (!secret) throw new SigV4Error("Unknown access key");

    const signedList = parts.SignedHeaders.split(";");
    const canonicalHeaders = signedList.map((h) => `${h}:${headers[h] || ""}\n`).join("");
    const amzDate = headers["x-amz-date"] || "";
    const payloadHash = sha256Hex(Buffer.from(req.body || "", "utf8"));
    const canonical_request = `${method}\n${u.pathname || "/"}\n\n${canonicalHeaders}\n${parts.SignedHeaders}\n${payloadHash}`;
    const string_to_sign = `AWS4-HMAC-SHA256\n${amzDate}\n${scope}\n${sha256Hex(canonical_request)}`;

    const kDate = hmacBuf("AWS4" + secret, dateStamp);
    const kRegion = hmacBuf(kDate, region);
    const kService = hmacBuf(kRegion, service);
    const kSigning = hmacBuf(kService, "aws4_request");
    const expected = hmacBuf(kSigning, string_to_sign).toString("hex");
    if (expected !== parts.Signature) throw new SigV4Error("Signature mismatch");

    return {
      name, valid: true, mode: "header", access_key: accessKey, credential_scope: scope,
      canonical_request, string_to_sign, signature: expected, error: null,
    };
  } catch (err) {
    return {
      name, valid: false, mode: null, access_key: null, credential_scope: null,
      canonical_request: null, string_to_sign: null, signature: null,
      error: err?.message || String(err),
    };
  }
}
