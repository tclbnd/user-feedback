# sigv4auth

Zero-dependency Node.js (ESM) server-side **AWS Signature Version 4 (`AWS4-HMAC-SHA256`)** request and presigned URL verification engine.

## Layout

- `src/sigv4.mjs`: Exports `verifySigV4(input)` and `SigV4Error`.
- `bin/sigv4-verify.mjs`: CLI verifying JSON request cases.
- `fixtures/`: Sample JSON cases (`basic_get.json`, `presigned_s3.json`).
- `tests/test_sigv4.mjs`: `node:test` suite.

## Input JSON

```json
{
  "name": "basic_get",
  "service": "ec2",
  "region": "us-east-1",
  "now": "20260601T120000Z",
  "credentials": { "AKIAIOSFODNN7EXAMPLE": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY" },
  "request": {
    "method": "GET",
    "url": "https://ec2.us-east-1.amazonaws.com/status",
    "headers": [["Host", "ec2.us-east-1.amazonaws.com"], ["X-Amz-Date", "20260601T120000Z"], ["Authorization", "AWS4-HMAC-SHA256 ..."]],
    "body": ""
  }
}
```

- `name` (optional): defaults to filename stem. `service` / `region` (optional): expected credential scope values.
- `now` (optional): UTC timestamp (`YYYYMMDDTHHMMSSZ` or `YYYY-MM-DDTHH:MM:SSZ`). Header auth enforces ±15 min (`±900s`) skew; presigned URLs enforce `1..604800`s `X-Amz-Expires` and `amz_date - 900s <= now <= amz_date + expires`.
- `request`: `method`, `url` (full URL or path+query), `headers` (`[[name, value], ...]` or object), optional `body` (UTF-8) or `body_b64` (Base64).
- Supports both `Authorization` header auth and query-string presigned URLs (`X-Amz-Algorithm`, `X-Amz-Credential`, `X-Amz-Date`, `X-Amz-Expires`, `X-Amz-SignedHeaders`, `X-Amz-Signature`). For `s3`, `x-amz-content-sha256: UNSIGNED-PAYLOAD` and presigned `UNSIGNED-PAYLOAD` are supported.

## CLI & Output Contract

```bash
node bin/sigv4-verify.mjs fixtures/basic_get.json [more.json ...]
```

Prints a JSON array (argument order) to `stdout` and exits `0` (`2` if no args). Each item:

```json
{
  "name": "basic_get",
  "valid": true,
  "mode": "header",
  "access_key": "AKIAIOSFODNN7EXAMPLE",
  "credential_scope": "20260601/us-east-1/ec2/aws4_request",
  "canonical_request": "...",
  "string_to_sign": "...",
  "signature": "<64-char lowercase hex>",
  "error": null
}
```

- Failed verification returns `valid: false` and a non-empty `error` message.
