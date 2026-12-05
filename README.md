# s3sigv4 — AWS Signature Version 4 规范请求、签名与预签名 URL 验签引擎

纯 Python 3.9+ 标准库实现，遵循 AWS 官方文档 *Signature Version 4 signing process*（含 Amazon S3 的 SigV4 变体与 Query String 预签名认证）及 RFC 3986。

## CLI 契约

```bash
python3 -B s3sigv4_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema 时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。签名层面的拒绝不属于 Schema 错误，只体现在单条结果的 `ok: false`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`。请求对象 `Request`：
- `method`、`service`、`region`：非空字符串；`service` 为 `"s3"` 时按 S3 变体处理，其余按通用服务处理。
- `path`：以 `/` 开头的未编码路径（Unicode 原文）；`query`：`[[key, value], ...]` 未编码键值对，默认 `[]`，允许重复键与空值。
- `headers`：`[[name, value], ...]`，名称不区分大小写；`payload`：请求体文本（UTF-8），默认 `""`，`null` 视同 `""`。
- `signed_headers`：可选的头名列表，缺省时签入全部请求头。

操作：
- `{"op": "canonical", "request": Request}`
- `{"op": "sign", "request": Request, "credentials": {"access_key": str, "secret_key": str}}`：签名时间取自 `x-amz-date` 头。
- `{"op": "presign", "request": Request, "credentials": {...}, "amz_date": "YYYYMMDDTHHMMSSZ", "expires": int}`
- `{"op": "verify", "request": Request, "credentials": {...}, "now": "YYYYMMDDTHHMMSSZ"}`：请求带 `Authorization` 头时按头部签名校验，否则 `query` 中含 `X-Amz-Signature` 时按预签名 URL 校验。

## 行为约定

- 签名算法固定 `AWS4-HMAC-SHA256`，凭证范围为 `<YYYYMMDD>/<region>/<service>/aws4_request`，签名为小写十六进制。
- 存在 `x-amz-content-sha256` 头时，其值即为载荷哈希（可为 `UNSIGNED-PAYLOAD`）；预签名 URL 在 S3 下载荷哈希固定为 `UNSIGNED-PAYLOAD`。
- 头部签名请求与 `now` 的时间差绝对值超过 900 秒视为时钟偏移；预签名 `X-Amz-Expires` 合法范围为 `1..604800` 秒，`now` 晚于 `X-Amz-Date + X-Amz-Expires` 才算过期。

## 输出与错误码

- `canonical`：`{"op", "ok": true, "error_code": null, "canonical_request": str, "signed_headers": str, "payload_hash": str}`。
- `sign`：`{..., "string_to_sign": str, "signature": str, "authorization": str}`；`presign`：`{..., "string_to_sign": str, "signature": str, "query": str}`，`query` 为规范查询串末尾追加 `&X-Amz-Signature=<签名>`。
- `verify`：`{..., "mode": "header"|"query", "access_key": str}`。
- 失败只输出 `{"op": str, "ok": false, "error_code": str}`，错误码：`BAD_DATE`、`MISSING_DATE`、`MISSING_AUTH`、`MALFORMED_AUTH`、`MALFORMED_QUERY`、`UNKNOWN_ACCESS_KEY`、`SCOPE_MISMATCH`、`HOST_NOT_SIGNED`、`MISSING_HEADER`、`EXPIRES_OUT_OF_RANGE`、`EXPIRED`、`REQUEST_TIME_SKEWED`、`SIGNATURE_MISMATCH`。
