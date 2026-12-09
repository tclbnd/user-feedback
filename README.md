# gwguard

零信任 API 网关路由策略安全净化与控制台插件构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node gwguard.mjs clean <gateway.json>
node gwguard.mjs audit <dist_dir>
node gwguard.mjs bench
node --test tests/test_basic.mjs
```

## 路由策略净化（`clean`）

输入 JSON 包含 `{ "routes": [ ... ] }`：

1. **路径穿越与上游 SSRF 拦截（`blocked_routes`）**：
   - `path` 与 `rewrite` 禁含 `..`、`%2e%2e`（不区分大小写）、`%2f`、`%5c`、`\`、`%00`/`\0` 或 `//`；
   - `upstream` 必须为公网 `https://` 且无 userinfo、非私网/环回/云元数据主机；
   - 任一违规即移除该路由并计 `blocked_routes += 1`。
2. **鉴权、限流、跨域与必剥离头加固（`hardened_auth`）**：
   - `authMode` 仅允许 `mtls`/`oidc`/`jwt-rs256`（不区分大小写），其余或缺失改写为 `"oidc"`（`+1`）；
   - `rateLimitPerMin` 缺失、非正数或 `> 10000` 时改为 `1000`（`+1`）；
   - `corsOrigin` 存在且非公网 `https://`（如 `"*"`/`"null"`/`http://`）时改为 `"https://console.public.test"`（`+1`）；
   - `stripHeaders` 须包含 `"X-Forwarded-For"`、`"X-Original-URL"`、`"X-Rewrite-URL"`（不区分大小写判定），每补加一项计 `hardened_auth += 1`。
3. **头部走私与 CRLF 注入净化（`blocked_headers`）**：
   - 从 `addHeaders` 剔除含 `\r`/`\n` 的键值以及走私/伪造头（不区分大小写：`Host`, `Transfer-Encoding`, `Content-Length`, `Connection`, `Keep-Alive`, `Proxy-Authorization`, `X-Forwarded-For`, `X-Real-IP`, `X-Original-URL`, `X-Rewrite-URL`），每剔除 1 项计 `blocked_headers += 1`。
4. **原型链与错误页 XSS 净化（`sanitized_pages`）**：
   - 剔除顶层、路由及 `addHeaders` 内的 `__proto__`/`constructor`/`prototype` 污染键（每项 `+1`）；
   - 对 `errorPageHtml` 迭代清除注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（发生改动 `+1`）。

输出 JSON：
`{"ok":true,"routes_kept":K,"blocked_routes":BR,"hardened_auth":HA,"blocked_headers":BH,"sanitized_pages":SP,"config":{"routes":[...]}}`

## 网关控制台插件审计（`audit`）

读取 `<dist_dir>/gateway-manifest.json`（含 `entry`、`policySchema`、`plugins`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_links":[...],"unknown_policies":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：目录下未在 `plugins[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `policySchema`），升序；
- `missing_files`：越界或不存在的插件文件及缺失 `policySchema`；
- `missing_links`：悬空插件关联 `<from>-><to>`；
- `unknown_policies`：插件 `policies` 中未在 `policySchema` 的 `allowedPolicies` 声明的 `<id>:<policy>`；
- `sri_issues`：`ingress`/`auth`/`panel` 插件缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`plugins[*].links` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
