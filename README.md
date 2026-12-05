# oauth1a — OAuth 1.0a 签名基串、签名生成与验签

纯 Python 3.9+ 标准库实现，遵循 RFC 5849（The OAuth 1.0 Protocol）与 RFC 3986。

## CLI 契约

```bash
python3 -B oauth1a_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema（URL 不是绝对 `http`/`https`、字段类型错误、未知 `op`）时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。认证层面的拒绝只体现在单条结果的 `ok: false`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`。请求对象 `Request`：`method`、`url`（已编码的绝对 URL，可含查询串）、`headers`（`[[name, value], ...]`，默认 `[]`）、`content_type`（默认 `null`）、`body`（默认 `""`）。
- `{"op": "base_string", "request": Request}`
- `{"op": "sign", "request": Request, "consumer_secret": str, "token_secret": str|null}`：签名方法取自请求中的 `oauth_signature_method`。
- `{"op": "verify", "request": Request, "credentials": {"consumer_key", "consumer_secret", "token", "token_secret"}, "now": int}`：`token` 与 `token_secret` 可为 `null`。同一输入文件内的 `verify` 共享一个重放记录，按出现顺序执行。

## 行为约定

- 参数来源、`realm` 与 `oauth_signature` 的排除范围、表单解码、百分号编码与排序规则按 RFC 5849 §3.4.1.3 与 §3.6；`Authorization` 头按 §3.5.1 解析（名称不区分大小写，取第一个 `OAuth` 方案的头）。
- Base String URI 按 §3.4.1.2；签名方法只支持 `HMAC-SHA1`（Base64）与 `PLAINTEXT`，密钥构造按 §3.4.2 与 §3.4.4。
- 验签检查顺序：头部格式、协议参数重复、必填参数（`oauth_consumer_key`、`oauth_signature_method`、`oauth_signature`）、`oauth_version`（若出现须为 `1.0`）、签名方法、`HMAC-SHA1` 下的 `oauth_timestamp` 与 `oauth_nonce`、消费方、令牌、时间戳格式与时间窗（与 `now` 相差超过 300 秒为过期）、签名、nonce。
- nonce 记录键为 `(consumer_key, token, timestamp, nonce)`，`token` 缺失按空串计；只有完整通过验签的请求才会登记 nonce。

## 输出与错误码

- `base_string`：`{"op", "ok": true, "error_code": null, "base_string": str, "normalized_params": str, "base_uri": str}`。
- `sign`：`{..., "base_string": str, "signature": str}`；`verify`：`{..., "consumer_key": str, "token": str|null}`。
- 失败只输出 `{"op": str, "ok": false, "error_code": str}`，错误码：`MALFORMED_HEADER`、`DUPLICATE_PARAM`、`MISSING_PARAM`、`BAD_VERSION`、`UNSUPPORTED_METHOD`、`UNKNOWN_CONSUMER`、`UNKNOWN_TOKEN`、`BAD_TIMESTAMP`、`TIMESTAMP_EXPIRED`、`SIGNATURE_MISMATCH`、`NONCE_REUSED`。
