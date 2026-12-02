# dpopgate

`dpopgate` 是零依赖 Node.js（ESM）服务端资源网关 DPoP 令牌绑定校验引擎，遵循 **RFC 9449（OAuth 2.0 Demonstrating Proof of Possession）** 与 **RFC 7638（JSON Web Key Thumbprint）**，支持多请求会话校验与防重放。

## 目录结构

`bin/dpop-check.mjs`（CLI 入口）、`src/dpop.mjs`（导出 `evaluateSession`、`computeJwkThumbprint`、`normalizeHtu`）、`fixtures/`、`tests/test_dpop.mjs`。

## 输入 JSON 格式

CLI 接受一个或多个会话 JSON 文件，每个文件为一个对象：

```json
{
  "name": "basic_token_bind",
  "policy": { "allowed_algs": ["ES256", "RS256"], "max_age": 300, "clock_skew": 60, "jti_ttl": 360, "require_nonce": false, "nonces": [] },
  "tokens": {
    "<access_token>": { "active": true, "sub": "u-1", "cnf": { "jkt": "<thumbprint>" }, "nbf": 1700000000, "exp": 1700003600 }
  },
  "requests": [
    {
      "id": "r1", "now": 1700000100, "method": "GET", "url": "https://api.example.com/v1/orders",
      "headers": [["Authorization", "DPoP <access_token>"], ["DPoP", "<jwt>"]]
    }
  ]
}
```

- `policy`（可选）：`allowed_algs`（默认 `["ES256", "RS256"]`）、`max_age`（默认 `300`）、`clock_skew`（默认 `60`）、`jti_ttl`（默认 `max_age + clock_skew`）、`require_nonce`（默认 `false`）、`nonces`（有效挑战列表，首项为待下发值）。
- `tokens`（可选）：访问令牌元数据表，含 `active`、`cnf.jkt` 及可选 `nbf`/`exp`。
- `requests`：按时间顺序到达的请求数组；单条请求可附带 `rotate_nonce` 字符串，表示该请求到达前网关已将有效挑战切换为该值。

## CLI 与输出契约

```bash
node bin/dpop-check.mjs fixtures/basic_token_bind.json [more.json ...]
```

向标准输出打印 JSON 数组（缺参数退出码 `2`，正常处理退出码 `0`），每个文件对应一项：

```json
[{
  "name": "basic_token_bind", "valid": true, "accepted": 1, "rejected": 0,
  "results": [
    {
      "id": "r1", "valid": true, "jkt": "...", "alg": "ES256", "htm": "GET",
      "htu": "https://api.example.com/v1/orders", "jti": "...",
      "error_code": null, "dpop_nonce": null, "error": null
    }
  ]
}]
```

- 顶层 `valid` 当且仅当存在至少一条请求且 `rejected === 0` 时为 `true`。
- 拒收项 `valid` 为 `false`，`error_code` 为 `invalid_dpop_proof` / `invalid_token` / `use_dpop_nonce` / `invalid_request`，`error` 为非空说明；`use_dpop_nonce` 时在 `dpop_nonce` 返回服务端挑战值，其余为 `null`。
