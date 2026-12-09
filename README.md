# tfguard

基础设施即代码（IaC）模块安全净化与插件注册表前端构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node tfguard.mjs clean <iac.json>
node tfguard.mjs audit <dist_dir>
node tfguard.mjs bench
node --test tests/test_basic.mjs
```

## 模块配置净化（`clean`）

输入 JSON 包含 `{ "modules": [...], "resources": [...], "variables": [...] }`：

1. **外部模块来源与版本固定（`blocked_modules`）**：
   - 仅放行：① 安全相对路径 `./...`（无 `..`）；② `https://<公网主机>/...` 或 `git::https://<公网主机>/...?ref=<40位小写十六进制>`（禁止 `http://`、私网/环回/云元数据主机，以及无 40 位 SHA 的 `git::` 或 `?ref=`）；③ 标准三段注册表名 `<ns>/<name>/<provider>` 且携带精确语义版本 `^\d+\.\d+\.\d+$`；
   - 违规条目从 `modules` 中移除，每条计 `blocked_modules += 1`。
2. **云资源权限与网络安全收口（`blocked_iam_risks` / `hardened_resources`）**：
   - `properties.policyStatements`：对 `effect === "Allow"` 的语句，若 `actions` 含 `"*"`/`"*:*"`/`"iam:*"` 且 `resources` 含 `"*"` 则整条语句删除（`blocked_iam_risks += 1`）；若 `resources` 非通配但 `actions` 含 `"*"`/`"*:*"`/`"iam:*"` 则仅剔除这些通配动作（每剔除 1 项 `blocked_iam_risks += 1`）；
   - `properties.ingress`：删除 `cidr` 为 `"0.0.0.0/0"` 或 `"::/0"` 且 `[fromPort, toPort]` 覆盖高危管理端口 `{22, 3389, 5432, 3306, 6379, 27017}` 或全端口 `0..65535` 的规则（每条 `blocked_iam_risks += 1`）；
   - `properties.publicAccess === true` → 改 `false`（`blocked_iam_risks += 1`）；`properties.encrypted !== true` → 置 `true`（原为 `false` 计 `hardened_resources += 1`）；`properties.tlsMinVersion` 若为 `SSLv3`/`TLS1.0`/`TLS1.1` → 改 `"TLS1.2"`（`hardened_resources += 1`）；
   - `tags`：剔除 `__proto__`/`constructor`/`prototype` 污染键（每项 `sanitized_tags += 1`）；对字符串值迭代清除注释/非标准注释、嵌套危险标签（`script|style|iframe|object|embed|svg|math|form|template|noscript`）、`on*` 事件属性、实体解码后危险协议（`javascript:`/`vbscript:`/`data:`）及危险 `style` 表达式（改动则 `sanitized_tags += 1`）。
3. **明文凭据变量脱敏（`redacted_secrets`）**：
   - `variables` 中 `default` 为非空字符串且非 `vault:`/`kms:`/`var:` 引用时，若变量名命中敏感词或值命中密钥模式（`AKIA...`/`ghp_...`/`tfp_...`/`sk-...`/PEM 私钥/JWT），置 `default = null`、`sensitive = true` 并计 `redacted_secrets += 1`。

输出 JSON：
`{"ok":true,"modules_kept":M,"blocked_modules":B,"blocked_iam_risks":I,"hardened_resources":H,"redacted_secrets":R,"sanitized_tags":T,"config":{...}}`

## 插件注册表构建审计（`audit`）

读取 `<dist_dir>/registry-manifest.json`（含 `entry`、`providerSchema`、`plugins`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_deps":[...],"unknown_providers":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：目录下未在 `plugins[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `providerSchema`），升序；
- `missing_files`：越界或不存在的插件文件及缺失的 `providerSchema`；
- `missing_deps`：悬空依赖 `<from>-><to>`；
- `unknown_providers`：插件 `providers` 中未在 `providerSchema` 的 `approvedProviders` 声明的 `<id>:<provider>`；
- `sri_issues`：`core`/`provider`/`widget` 缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`plugins[*].deps` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
  - 生成位置 `genLine` 为 1 基行号、`genCol` 为 0 基列；原始位置 `origLine` 为 1 基行号、`origCol` 为 0 基列；`kind` 取 `akia`/`ghp`/`tfp`/`sk`/`pem`/`jwt`。
  - 同时从 bundle 命中点正向映射、从 `sourcesContent` 命中点反向归并生成位置，按七元组去重并按 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)` 升序输出。

## 性能基线（`bench`）

`bench` 输出 `elapsed_s`（6 轮 × 140 次 clean + 6 次 audit 的总耗时）与 `rss_mib`（进程峰值驻留内存）。验收口径：`elapsed_s ≤ 0.45`、`rss_mib ≤ 180`。
