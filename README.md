# x509guard

Zero-dependency Node.js (ESM) ASN.1 DER and X.509 v3 certificate parser and mTLS policy gate following **ITU-T X.690 (DER)**, **RFC 5280**, and **RFC 6125 / RFC 9525**.

## Layout

- `src/x509.mjs`: Exports `parseCertificate(derBuffer)`, `evaluateCase(input)`, and `X509Error`.
- `bin/certcheck.mjs`: CLI inspecting JSON evaluation cases.
- `fixtures/`: Sample cases (`client_ok.json`, `mtls_strict.json`).
- `tests/test_x509.mjs`: `node:test` suite.

## Input JSON

```json
{
  "name": "client_ok",
  "cert_der_b64": "<base64 DER>",
  "cert_pem": "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----",
  "now": "2026-06-01T00:00:00Z",
  "policy": { "hostname": "api.svc.internal", "ip": "10.20.30.40", "require_key_usage": ["digitalSignature"], "allow_ca": false }
}
```

- Provide `cert_der_b64` or `cert_pem`; `name` defaults to filename stem.
- `now` (optional): ISO-8601 UTC timestamp for inclusive validity (`not_before <= now <= not_after`).
- `policy` (optional): `hostname`, `ip` (IPv4/IPv6), `require_key_usage` (RFC 5280 names), `allow_ca` (default `true`), `require_ca` (default `false`).

## CLI & Output Contract

```bash
node bin/certcheck.mjs fixtures/client_ok.json [more.json ...]
```

Prints a JSON array (argument order) to `stdout` and exits `0` (`2` if no args). Each item:

```json
{
  "name": "client_ok", "der_valid": true, "allowed": true, "error": null, "reasons": [],
  "cert": {
    "version": 3, "serial_hex": "1a2b3c", "signature_oid": "1.2.840.113549.1.1.11",
    "issuer": { "CN": "Internal CA" }, "subject": { "CN": "api.svc.internal" },
    "not_before": "2026-01-01T00:00:00Z", "not_after": "2027-01-01T00:00:00Z",
    "basic_constraints": { "present": true, "critical": true, "ca": false, "path_len": null },
    "key_usage": ["digitalSignature"],
    "san": { "dns": ["api.svc.internal"], "ip": ["10.20.30.40"] },
    "extensions": [{ "oid": "2.5.29.19", "critical": true, "recognized": true }]
  }
}
```

- Recognized extensions: `2.5.29.19` (BasicConstraints), `2.5.29.15` (KeyUsage), `2.5.29.17` (SubjectAltName), `2.5.29.14` (SKI), `2.5.29.35` (AKI), `2.5.29.37` (EKU). Unknown `critical` extensions must be rejected (`der_valid: true, allowed: false`).
- Strict DER/X.509 encoding errors yield `der_valid: false`, `allowed: false`, non-empty `error`, `cert: null`.
- `serial_hex`: minimal lowercase hex of positive serial; `san.ip`: dotted IPv4 or RFC 5952 lowercase canonical IPv6.
