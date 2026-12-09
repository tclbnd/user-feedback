# gitopsguard

GitOps 声明式同步配置安全净化与运维面板前端构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node gitopsguard.mjs clean <gitops.json>
node gitopsguard.mjs audit <dist_dir>
node gitopsguard.mjs bench
node --test tests/test_basic.mjs
```

## 同步配置净化（`clean`）

输入 JSON 包含 `{ "apps": [ ... ] }`：

1. **仓库地址、路径与不可变修订校验（`blocked_apps`）**：
   - `repoUrl` 必须为公网 `https://` 且无 userinfo、非私网/环回/云元数据主机；
   - `path` 须为安全相对路径（非空、非 `/` 开头、不含 `..` 或 `\`）；
   - `targetRevision` 须匹配 40 位小写十六进制 SHA（`/^[0-9a-f]{40}$/`）或精确语义版本标签（`/^v?\d+\.\d+\.\d+$/`）；
   - 任一违规即整条应用移除并计 `blocked_apps += 1`。
2. **分支保护与空同步策略加固（`hardened_policies`）**：
   - `allowEmpty === true` 置 `false`（`+1`）；
   - 补全/加固 `branchProtection`：`requireReviews < 2` 改 `2`（原显式 `< 2` 计 `+1`），`requireSignedCommits` 强制 `true`（原显式 `false` 计 `+1`），`allowForcePush` 与 `allowDeletions` 强制 `false`（原显式 `true` 各计 `+1`）。
3. **预同步钩子防注入与环境变量脱敏（`blocked_hooks` / `redacted_secrets`）**：
   - `preSyncHook` 命中 Shell 拼接或外联提权特征（`|`, `;`, `&&`, `||`, `` ` ``, `$(`, `curl `, `wget `, `nc `, `bash -c`, `sh -c`, `/bin/sh`, `chmod +s`）时清空为 `""`（`blocked_hooks += 1`）；
   - `env` 中非 `vault:`/`secretRef:`/`kms:` 引用的敏感变量名或密钥模式值（`AKIA...`/`ghp_...`/`gitops_tok_...`/`sk-...`/PEM 私钥/JWT）替换为 `"<REDACTED>"`（`redacted_secrets += 1`）。
4. **原型链污染与说明 XSS 净化（`sanitized_fields`）**：
   - 剔除顶层、应用及 `branchProtection` 中的 `__proto__`/`constructor`/`prototype` 污染键（每项 `+1`）；对 `descriptionHtml` 迭代清除注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（改动 `+1`）。

输出 JSON：
`{"ok":true,"apps_kept":K,"blocked_apps":BA,"hardened_policies":HP,"blocked_hooks":BH,"redacted_secrets":RS,"sanitized_fields":SF,"config":{"apps":[...]}}`

## 运维面板构建审计（`audit`）

读取 `<dist_dir>/ops-manifest.json`（含 `entry`、`roleSchema`、`modules`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_deps":[...],"unknown_roles":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：未在 `modules[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `roleSchema`），升序；
- `missing_files`：越界或不存在的模块文件及缺失 `roleSchema`；
- `missing_deps`：悬空依赖 `<from>-><to>`；
- `unknown_roles`：模块 `roles` 中未在 `roleSchema` 的 `allowedRoles` 声明的 `<id>:<role>`；
- `sri_issues`：`core`/`sync`/`view` 模块缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`modules[*].deps` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
