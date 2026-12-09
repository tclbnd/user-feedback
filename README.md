# oauthguard

OAuth2 / OIDC 身份提供商与客户端配置抗开放重定向/弱签名算法/端点 SSRF/PKCE 降级净化，以及认证工具包发布目录（`auth-manifest.json` + Scope 对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node oauthguard.mjs clean <oidc.json>
node oauthguard.mjs audit <dist_dir>
node oauthguard.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <oidc.json>`

输入 JSON 包含 `provider`（OIDC 发现元数据）与 `clients`（客户端配置数组），输出 JSON：

```json
{
  "ok": true,
  "config": {},
  "oidc_violations": [],
  "blocked_ssrf": 0,
  "blocked_alg": 0,
  "blocked_redirect": 0,
  "blocked_flow": 0
}
```

净化规则：
- **安全公网 HTTPS URL 规则**：必须以 `https://` 开头、无空白控制字符、无 `\`、无 `@` 凭据段、无 `*` 通配符、路径中无 `..` 段，且主机名不得为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]`。
- **身份提供商 `provider` 净化**：
  - 端点字段列表：`issuer`、`jwks_uri`、`authorization_endpoint`、`token_endpoint`、`userinfo_endpoint`。凡存在且不符合安全公网 HTTPS URL 规则（或含 `#` 片段），删除该字段，`blocked_ssrf += 1`，记 `"provider:" + field`。
  - `id_token_signing_alg_values_supported`（数组）：强非对称签名算法白名单 `RS256`、`RS384`、`RS512`、`ES256`、`ES384`、`ES512`、`PS256`、`PS384`、`PS512`、`EdDSA`；剔除任何不在白名单内的算法（如 `none`、`HS256`、`HS384`、`HS512`、`RS1` 等），每剔除一个 `blocked_alg += 1`，有剔除记 `"provider:weak_signing_alg"`。
  - `code_challenge_methods_supported`（若存在数组）：剔除 `"plain"`（仅允许 `"S256"`），每剔除一项 `blocked_alg += 1`，有剔除记 `"provider:plain_pkce"`；若剔除后为空则置为 `["S256"]`。
- **客户端 `clients[]` 净化**（每项含 `client_id`）：
  - `redirect_uris`（数组）：每条回调地址必须符合安全公网 HTTPS URL 规则且不得包含 `#`（RFC 6749 §3.1.2 禁片段）；剔除所有违规回调，每剔除一条 `blocked_redirect += 1`，有剔除记 `client:${id}:unsafe_redirect`。
  - `grant_types`（数组）：禁止 `"implicit"`、`"password"`、`"urn:ietf:params:oauth:grant-type:password"`（大小写不敏感）；每剔除一项 `blocked_flow += 1`，有剔除记 `client:${id}:deprecated_grant`。
  - `response_types`（数组）：禁止任何按空白拆分后包含 `"token"` 或 `"id_token"` 的隐式/混合前端直出令牌响应类型（仅允许 `"code"`）；每剔除一项 `blocked_flow += 1`，有剔除记 `client:${id}:implicit_response`。
  - **PKCE 强制纠偏**：若 `require_pkce !== true`，置为 `true`，`blocked_flow += 1`，记 `client:${id}:pkce_disabled`；若 `pkce_method` 存在且不等于 `"S256"`，改为 `"S256"`，`blocked_alg += 1`，记 `client:${id}:weak_pkce_method`。
  - **公共客户端或硬编码密钥脱敏**：若存在非空字符串 `client_secret` 且未以 `env:` 或 `vault:` 开头，将其替换为 `"***REDACTED***"`，`blocked_flow += 1`，记 `client:${id}:plaintext_secret`。
- `oidc_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/auth-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.json`/`.map` 文件，输出 JSON：

```json
{
  "ok": true,
  "orphan_assets": [],
  "broken_refs": [],
  "sri_failures": [],
  "import_cycles": [],
  "secret_findings": []
}
```

`auth-manifest.json` 结构包含：
- `sdkEntry`: `{ "file": "assets/auth-sdk.js", "integrity": "..." }`
- `oidcConfigFile`: `"assets/oidc-discovery.json"`（可选，包含 `scopes_supported: [...]`）
- `adapters`: `{ "<aid>": { "file": "assets/...", "scopes": [...], "imports": [...], "integrity": "..." } }`
- `modules`: `{ "<mKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.json` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `sdkEntry.file`、`oidcConfigFile`、`adapters[*].file`、`modules[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `sdkEntry.file`（`entry: "sdkEntry"`）、`oidcConfigFile`（`entry: "oidcConfigFile"`）、`adapters[id].file`、`modules[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `adapters[id].imports[]` 或 `modules[k].imports[]` 中某键既不在 `adapters` 也不在 `modules` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若 `oidcConfigFile` 存在且可解析为 JSON 并包含 `scopes_supported` 数组，检查每个 `adapters[id].scopes[]`：凡不在 `scopes_supported` 里的 scope，记 `{"entry": id, "ref": scope, "reason": "undeclared_scope"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `sdkEntry`、所有 `adapters[id]` 与所有 `modules[k]`：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `sdkEntry`、所有 `adapters[id]` 及 `isCritical === true` 的 `modules[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `adapters` 与 `modules` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node oauthguard.mjs bench` 执行大规模认证配置净化与认证工具包发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
