# helmguard

Helm 应用包（Chart）安全净化与制品商店前端构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node helmguard.mjs clean <chart.json>
node helmguard.mjs audit <dist_dir>
node helmguard.mjs bench
node --test tests/test_basic.mjs
```

## 应用包安全净化（`clean`）

输入 JSON 包含 `{ "name", "version", "dependencies", "hooks", "values", "templates", "notesTemplate" }`：

1. **依赖仓库与版本摘要固定（`blocked_deps`）**：
   - `dependencies` 每条须满足：`repository` 为公网 `https://` 或 `oci://`（无 userinfo、无私网/环回/云元数据主机）；`version` 为精确 `^\d+\.\d+\.\d+$`；`digest` 为 `^sha256:[0-9a-f]{64}$`；违规项移除并计 `blocked_deps += 1`。
2. **生命周期钩子与模板防注入（`blocked_hooks` / `hardened_policies`）**：
   - `hooks`：若 `command` 含 Shell 拼接/注入或外联提权特征（`|`, `;`, `&&`, `||`, `` ` ``, `$(`, `curl `, `wget `, `nc `, `bash -c`, `sh -c`, `/bin/sh`, `chmod +s`, `chroot`），整条移除（`blocked_hooks += 1`）；保留钩子若 `runAsRoot === true` 置 `false`（`hardened_policies += 1`），`serviceAccount` 为 `cluster-admin` 或 `default` 改写为 `"restricted-hook-sa"`（`hardened_policies += 1`）；
   - `templates`：若 `path` 含 `..` 或绝对路径则移除（`blocked_hooks += 1`）；若 `body` 中的 `{{ ... }}` 表达式调用危险函数（`env`/`expandenv`/`lookup`/`Files.Get` 访问 `/etc/` 或 `..`），移除对应 `{{ ... }}` 块（每移除 1 处 `blocked_hooks += 1`）。
3. **嵌套配置值脱敏与部署说明净化（`redacted_secrets` / `sanitized_templates`）**：
   - 递归清理 `values` 中的 `__proto__`/`constructor`/`prototype` 键（每项 `sanitized_templates += 1`）；对非 `secretRef:`/`vault:`/`kms:` 引用的敏感键名或密钥模式值（`AKIA...`/`ghp_...`/`helm_tok_...`/`sk-...`/PEM 私钥/JWT）替换为 `"<REDACTED>"`（每项 `redacted_secrets += 1`）；
   - 对 `notesTemplate` 迭代净化注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（改动则 `sanitized_templates += 1`）。

输出 JSON：
`{"ok":true,"deps_kept":D,"hooks_kept":H,"blocked_deps":BD,"blocked_hooks":BH,"hardened_policies":HP,"redacted_secrets":RS,"sanitized_templates":ST,"chart":{...}}`

## 制品商店构建审计（`audit`）

读取 `<dist_dir>/store-manifest.json`（含 `entry`、`catalogSchema`、`assets`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_deps":[...],"unknown_channels":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：未在 `assets[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `catalogSchema`），升序；
- `missing_files`：越界或不存在的资产文件及缺失 `catalogSchema`；
- `missing_deps`：引用不存在资产键的 `<from>-><to>`；
- `unknown_channels`：资产 `channels` 中未在 `catalogSchema` 的 `allowedChannels` 声明的 `<id>:<channel>`；
- `sri_issues`：`shell`/`chart-ui`/`shared` 资产缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`assets[*].deps` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
