# extguard

浏览器扩展 Manifest V3 安全净化与扩展分包构建产物审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node extguard.mjs clean <manifest.json>
node extguard.mjs audit <dist_dir>
node extguard.mjs bench
node --test tests/test_basic.mjs
```

## 扩展清单净化（`clean`）

输入为扩展清单 JSON：

1. **权限与宿主匹配收口（`blocked_permissions` / `hardened_policies`）**：
   - 将 `manifest_version` 强制置为 `3`（原值非 `3` 计 `hardened_policies += 1`）；
   - 从 `permissions` 剔除高危权限（不区分大小写）：`debugger`, `nativeMessaging`, `proxy`, `cookies`, `history`, `webRequestBlocking`, `management`, `privacy`, `browsingData`, `clipboardRead`（每移除 1 项 `blocked_permissions += 1`）；
   - 从 `host_permissions` 剔除 `<all_urls>`、`*://*/*`、`http://*`、`https://*/*`、`file://*`、`chrome://*`、`ftp://*` 以及指向私网/环回/云元数据主机的模式，仅保留明确公网 `https://<host>/...`（每移除 1 项 `blocked_permissions += 1`）。
2. **内容安全策略加固（`blocked_csp_risks` / `hardened_policies`）**：
   - 规范化 `content_security_policy.extension_pages`（缺失则补 `"script-src 'self'; object-src 'none'"` 并计 `hardened_policies += 1`）；
   - 剔除危险来源令牌：`'unsafe-inline'`, `'unsafe-eval'`, `'wasm-unsafe-eval'`, `*`, `http:`, `data:`, `blob:`, `filesystem:` 及 `script-src`/`default-src`/`object-src` 中的外部远程 URL 源（每剔除 1 项 `blocked_csp_risks += 1`）；确保 `script-src` 至少含 `'self'`、`object-src` 为 `'none'`（若原 `object-src` 非 `'none'` 则改写并计 `blocked_csp_risks += 1`）。
3. **内容脚本、暴露资源与外部连接防劫持（`blocked_injections`）**：
   - `content_scripts`：按相同公网 `https://` 规则过滤 `matches`；过滤远程 URL 或含 `..`/绝对路径的 `js`/`css`；若 `world === "MAIN"` 改为 `"ISOLATED"`（以上每项计 `blocked_injections += 1`）；若过滤后无有效 `matches` 或无脚本/样式则移除该条目；
   - `web_accessible_resources`：剔除违规 `matches` 与含 `*` 或 `..` 或绝对路径的 `resources`（每项 `blocked_injections += 1`），空条目移除；
   - `externally_connectable.matches`：按相同公网 `https://` 规则过滤（每项 `blocked_injections += 1`）。
4. **原型链与模板 XSS 净化（`sanitized_metadata`）**：
   - 剔除顶层及 `metadata` 内的 `__proto__`/`constructor`/`prototype` 污染键（每项 `+1`）；
   - 对 `description`、`popupTemplate` 及 `metadata` 字符串值迭代净化注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（发生改动每字段计 `+1`）。

输出 JSON：
`{"ok":true,"blocked_permissions":P,"blocked_csp_risks":C,"blocked_injections":J,"hardened_policies":H,"sanitized_metadata":M,"manifest":{...}}`

## 扩展分包构建审计（`audit`）

读取 `<dist_dir>/extension-build.json`（含 `entry`、`apiSchema`、`bundles`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_imports":[...],"unknown_apis":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：未在 `bundles[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `apiSchema`），升序；
- `missing_files`：越界或不存在的分包文件及缺失 `apiSchema`；
- `missing_imports`：引用不存在分包键的 `<from>-><to>`；
- `unknown_apis`：分包 `apis` 中未在 `apiSchema` 的 `allowedApis` 声明的 `<id>:<api>`；
- `sri_issues`：`background`/`content`/`popup`/`shared` 分包缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`bundles[*].imports` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
