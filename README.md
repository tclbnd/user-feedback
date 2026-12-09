# samlguard

SAML 2.0 单点登录身份提供商元数据安全净化与认证门户前端构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node samlguard.mjs clean <saml.json>
node samlguard.mjs audit <dist_dir>
node samlguard.mjs bench
node --test tests/test_basic.mjs
```

## 身份提供商配置净化（`clean`）

输入 JSON 包含 `{ "providers": [ ... ] }`：

1. **XML 实体注入与签名包裹防护（`blocked_xml_attacks`）**：
   - 对 `metadataXml` 清除 `<!DOCTYPE ...>`、`<!ENTITY ...>`、所有注释 `<!--...-->` / `<!--...--!>`、第 2 个及之后多余的 `<Signature>` / `<ds:Signature>` 块以及 `<Extensions>` 中嵌套的 `<Assertion>` 块（每清除 1 处计 `blocked_xml_attacks += 1`）。
2. **端点 SSRF 与开放重定向拦截（`blocked_endpoints`）**：
   - `ssoUrl`、`sloUrl`、`acsUrls` 必须为公网 `https://` 且无 `user@` 凭据段、非私网/环回/云元数据主机；`acsUrls` 亦禁含 `*` 或开放重定向查询键（`redirect`, `next`, `url`）；
   - `ssoUrl` 违规时移除整条提供商（`blocked_endpoints += 1`）；`sloUrl` 违规时删除该字段（`blocked_endpoints += 1`）；`acsUrls` 每剔除 1 条计 `+1`，若原配置提供了 `acsUrls` 且过滤后为空则移除整条提供商。
3. **密码算法与断言策略加固（`hardened_crypto`）**：
   - 弱签名算法（`sha1`/`md5`/`rsa-sha1`/`hmac-sha1`/`none` 或缺失）强制改 `"rsa-sha256"`（`+1`）；弱摘要算法（`sha1`/`md5`/`none` 或缺失）强制改 `"sha256"`（`+1`）；
   - `wantAssertionsSigned` 与 `wantResponseSigned` 强制 `true`（原为 `false` 各 `+1`）；`allowUnencryptedAssertion` 与 `allowIdpInitiated` 强制 `false`（原为 `true` 各 `+1`）；`allowedClockSkewSec` 钳制至 `[0, 120]`（原值 `> 120` 计 `+1`）。
4. **原型链与横幅 XSS 净化（`sanitized_ui`）**：
   - 剔除 `__proto__`/`constructor`/`prototype` 污染键（每项 `+1`）；对 `uiBanner` 迭代清除注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（发生改动 `+1`）。

输出 JSON：
`{"ok":true,"providers_kept":K,"blocked_xml_attacks":X,"blocked_endpoints":E,"hardened_crypto":C,"sanitized_ui":U,"config":{"providers":[...]}}`

## 认证门户构建审计（`audit`）

读取 `<dist_dir>/portal-manifest.json`（含 `entry`、`claimsSchema`、`modules`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_requires":[...],"unknown_claims":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：目录下未在 `modules[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `claimsSchema`），升序；
- `missing_files`：越界或不存在的模块文件及缺失 `claimsSchema`；
- `missing_requires`：引用不存在模块键的 `<from>-><to>`；
- `unknown_claims`：模块 `claims` 中未在 `claimsSchema` 的 `allowedClaims` 声明的 `<id>:<claim>`；
- `sri_issues`：`auth`/`federation`/`ui` 模块缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`modules[*].requires` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。行列均为 0 基（与 SourceMap 规范一致）；无映射时 `orig*` 为 `null`。`ok` 仅在七类检查全部为空时为 `true`。
