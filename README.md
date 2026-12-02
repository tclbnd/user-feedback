# httpsig

`httpsig` 是服务端 HTTP 报文签名校验工具，基于 Python 3.9 标准库，严格遵循 **RFC 9421（HTTP Message Signatures）** 与 **RFC 8941（Structured Field Values）**，支持请求与响应报文的 `hmac-sha256` 签名校验。

## 目录结构

`sigcheck.py`（CLI 入口）、`httpsig/__init__.py`、`httpsig/verifier.py`、`fixtures/`、`tests/test_httpsig.py`。

## 输入 JSON 格式

CLI 接受一个或多个 JSON 用例文件，每个文件为一个对象：

```json
{
  "name": "webhook_post",
  "now": 1700000050,
  "keys": {"gw-hmac-1": {"alg": "hmac-sha256", "secret_b64": "dGVzdC1zZWNyZXQta2V5LTAx"}},
  "request": {
    "method": "POST",
    "url": "https://api.example.com/v1/webhooks?env=prod",
    "headers": [
      ["Host", "api.example.com"],
      ["Content-Type", "application/json"],
      ["Signature-Input", "sig1=(\"@method\" \"content-type\");created=1700000000;keyid=\"gw-hmac-1\""],
      ["Signature", "sig1=:...:"]
    ]
  }
}
```

- `name`（可选）：用例名，缺省取文件名（不含扩展名）。
- `now`（可选）：整数 Unix 秒时间戳，提供时校验签名时间窗口（`created <= now` 且 `now < expires`）。
- `keys`：密钥表，键为 `keyid`，值为 `{"alg": "hmac-sha256", "secret_b64": "<Base64密钥>"}`（`alg` 缺省为 `"hmac-sha256"`）。
- `request`：请求报文，含 `method`、`url`（完整 URI 或配合 `scheme`/`Host` 的相对路径）、`headers`（`[[name, value], ...]` 或 `{name: value | [values...]}`），可选 `trailers`。
- `response`（可选）：存在时目标报文为响应（`request` 为关联请求），含整数 `status`、`headers`（可选 `trailers`）。
- `labels`（可选）：需校验的签名标签数组；省略时校验目标报文中出现的所有签名标签。

## CLI 与输出契约

```bash
python3 -B sigcheck.py fixtures/webhook_post.json [more_cases.json ...]
```

向标准输出打印 JSON 数组，每个输入文件对应一个对象：

```json
[{
  "name": "webhook_post", "target": "request", "valid": true, "error": null,
  "results": [
    {"label": "sig1", "valid": true, "keyid": "gw-hmac-1", "alg": "hmac-sha256", "signature_base": "...", "error": null}
  ]
}]
```

- `target` 为 `"request"` 或 `"response"`；仅当无顶层错误、至少存在一条结果且全部 `results[*].valid` 为 `true` 时，顶层 `valid` 为 `true`。
- 标签通过时 `valid` 为 `true`、`error` 为 `null`，并输出 `keyid`、`alg` 与 `signature_base`；失败时 `valid` 为 `false` 且 `error` 为非空说明。
