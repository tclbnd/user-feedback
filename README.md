# dpopgate

`dpopgate` 是零依赖 Node.js（ESM）服务端资源网关 DPoP 令牌绑定校验引擎，遵循 **RFC 9449（OAuth 2.0 Demonstrating Proof of Possession）** 与 **RFC 7638（JSON Web Key Thumbprint）**，支持多请求会话校验与防重放。

## 目录结构

`bin/dpop-check.mjs`（CLI 入口）、`src/dpop.mjs`（导出 `evaluateSession`、`computeJwkThumbprint`、`normalizeHtu`）、`fixtures/`、`tests/test_dpop.mjs`（30 个单测）、根目录 `test.mjs`（供裸 `node --test` 发现的桥接入口）。

运行测试：

```bash
npm test            # 等价于 node --test tests/test_dpop.mjs
node --test         # 通过根 test.mjs 桥接执行同一套测试
```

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

## 校验规则（RFC 9449 + RFC 7638）

`src/dpop.mjs` 的 `evaluateSession` 按请求顺序执行以下流水线，任何一步失败即产出对应 `error_code` 的拒收结果：

1. **请求头提取**：大小写不敏感地收集全部 `DPoP` 头（支持数组对、对象、`{name,value}` 行及数组值）。缺失 → `invalid_dpop_proof`；出现多个**互不相同**的 DPoP 值 → `invalid_dpop_proof`（重复但完全一致的头行视为传输冗余，照常校验）。
2. **JWT 结构与解码**：必须是三段式 JWT，头/负载为 JSON。
3. **头策略**：`typ` 必须为 `dpop+jwt`；`alg` 必须存在、属于非对称算法注册表（`ES256/ES384/ES512`、`RS256/RS384/RS512`、`PS256/PS384/PS512`、`EdDSA`）且在 `policy.allowed_algs` 内；`none` 与 `HS*` 一律拒绝。
4. **RFC 7638 缩略图**：`computeJwkThumbprint` 仅取各 kty 的必需成员（EC：`crv/kty/x/y`；RSA：`e/kty/n`；OKP：`crv/kty/x`），按成员名排序做最小化 JSON 后 SHA-256 + 无填充 base64url；`kid/use/alg` 等额外成员与字段顺序不影响结果。
5. **私钥泄漏检测**： proof JWK 中出现 `d/p/q/dp/dq/qi` 等私钥参数即拒收（`invalid_dpop_proof`），即使签名本身有效。
6. **非对称签名核验**：用头内 JWK 导出的公钥按算法验签；ES* 使用 JWS 原始 R‖S（IEEE P1363）编码，RS* 为 PKCS#1 v1.5，PS* 为 RSA-PSS（salt 长度=摘要长度），EdDSA 走 Ed25519。
7. **声明绑定**：`jti/htm/htu` 必需；`htm` 与请求方法大小写不敏感一致；`htu` 与请求 URL 均经 `normalizeHtu` 规范化（scheme/host 小写、去除 https:443/http:80 默认端口、保留非默认端口、解析 `.`/`..`、去除 query 与 fragment）后严格相等。
8. **时效窗口**：`iat` 相对请求 `now` 的年龄不得超过 `max_age + clock_skew`，未来偏差不得超过 `clock_skew`。
9. **重放窗口（会话状态）**：会话内维护 `jti → 首次到达时间/过期时间` 缓存；同一 `jti` 在 `jti_ttl`（默认 `max_age + clock_skew`）内再次出现即判重放 → `invalid_dpop_proof`；过期条目允许复用。
10. **挑战轮换（会话状态）**：初始有效挑战为 `policy.nonces[0]`；请求携带 `rotate_nonce` 时，处理该请求前将当前挑战切换为该值。`require_nonce: true` 时 proof 的 `nonce` 必须等于当前挑战；缺失或过期 → `use_dpop_nonce`，且结果 `dpop_nonce` 回填当前挑战值。
11. **访问令牌绑定**：存在 `Authorization` 头时提取令牌并查 `tokens` 元数据：未知 / `active:false` / 超出 `nbf`–`exp`（含 `clock_skew` 容差）→ `invalid_token`；`cnf.jkt` 与第 4 步缩略图不一致 → `invalid_token`；proof 携带 `ath` 时必须等于 `base64url(SHA-256(令牌 ASCII))`，不符 → `invalid_dpop_proof`。

`fixtures/gateway_replay_flow.json` 覆盖上述全部规则，预期结论：

| 请求 | 场景 | 结论 |
| --- | --- | --- |
| `r1_norm_ok` | 地址规范化 + ES256 验签 + 标准缩略图 + ath + 有效 nonce | 接受 |
| `r2_rs256_ok` | RS256 验签 + RSA 缩略图 + 非默认端口规范化 | 接受 |
| `r3_jti_replay` | 同一 `jti` 重放 | 拒收 `invalid_dpop_proof` |
| `r4_stale_nonce` | 挑战轮换后仍用旧 nonce | 拒收 `use_dpop_nonce`，`dpop_nonce="srv-nonce-v2"` |
| `r5_dup_header` | 两条完全相同的 DPoP 头 + 新挑战 v2 | 接受 |
| `r6_priv_leak` | JWK 内嵌 EC 私钥参数 `d` | 拒收 `invalid_dpop_proof` |

即该夹具汇总为 `accepted=3, rejected=3, valid=false`；`fixtures/basic_token_bind.json` 保持 `accepted=1, valid=true`。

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
