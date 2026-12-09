# k8sguard

云原生工作负载声明安全净化与控制台前端插件构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node k8sguard.mjs clean <workloads.json>
node k8sguard.mjs audit <dist_dir>
node k8sguard.mjs bench
node --test tests/test_basic.mjs
```

`bench` 输出 `{"ok":true,"elapsed_s":...,"peak_rss_mib":...,"workloads_kept":...,"audit_ok":...}`，其中 `peak_rss_mib` 取自 `process.resourceUsage().maxRSS`。

## 工作负载声明净化（`clean`）

输入 JSON 包含 `{ "workloads": [ ... ] }`，逐条执行以下净化并统计计数：

1. **宿主机逃逸阻断（`stripped_host_escape`）**：
   - 将 `hostNetwork`、`hostPID`、`hostIPC` 强制置为 `false`（原值为 `true` 时每项 `+1`）；
   - 将 `automountServiceAccountToken` 强制置为 `false`（原值为 `true` 时计入 `hardened_policies += 1`）；
   - 移除 `volumes` 中 `type` 为 `hostPath`（不区分大小写）或包含 `hostPath` 字段的卷（每项 `stripped_host_escape += 1`），并同步移除所有容器 `volumeMounts` 中引用已移除卷名的挂载项。
2. **特权与内核能力收口（`blocked_privileges` / `hardened_policies`）**：
   - 补全或加固每个容器的 `securityContext`：`privileged=false`、`allowPrivilegeEscalation=false`、`runAsNonRoot=true`、`readOnlyRootFilesystem=true`、`runAsUser` 为 `0` 或非正整数时置 `10001`（其中原值为违规显式值 `privileged:true` / `allowPrivilegeEscalation:true` / `runAsNonRoot:false` / `readOnlyRootFilesystem:false` / `runAsUser:0` 每项计 `blocked_privileges += 1`）；
   - 从 `capabilities.add` 剔除高危能力（不区分大小写，兼容 `CAP_` 前缀）：`ALL`, `SYS_ADMIN`, `SYS_PTRACE`, `SYS_MODULE`, `NET_ADMIN`, `NET_RAW`, `DAC_OVERRIDE`, `SETUID`, `SETGID`, `MKNOD`, `SYS_CHROOT`（每移除一项 `blocked_privileges += 1`）；
   - 确保 `capabilities.drop` 包含 `"ALL"`（若原本不含则补加并计 `hardened_policies += 1`）。
3. **镜像不可变摘要与仓库校验（`blocked_images`）**：
   - 容器 `image` 须匹配 `registry/repo@sha256:<64位小写十六进制>`，且仓库主机不得为 `localhost`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.16-31.*`、`0.0.0.0` 或 `[::1]`，也不得携带 `:latest` 标签；违规容器从 `containers` 移除（`blocked_images += 1`），若工作负载无剩余容器则整条移除。
4. **凭据脱敏（`redacted_secrets`）**：
   - 容器 `env` 中无 `valueFrom` 且 `value` 非 `secretRef:`/`vault:` 引用前缀时，若环境变量名命中敏感词（`SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ACCESS_KEY|CREDENTIAL`，不区分大小写）或值命中密钥模式（`AKIA...`、`ghp_...`、`sk-...`、`k8s_live_...`、PEM 私钥头、JWT），则改写为 `{ name, valueFrom: { secretRef: "redacted" } }` 并计 `redacted_secrets += 1`。
5. **注解防护（`sanitized_annotations`）**：
   - 过滤 `__proto__`、`constructor`、`prototype` 污染键（每项 `+1`）；
   - 对字符串值迭代清除 `<!--...-->` / `<!--...--!>` 注释、危险标签及其嵌套体（`script|style|iframe|object|embed|svg|math|form|template|noscript`）、`on*` 事件属性、实体解码后含 `javascript:`/`vbscript:`/`data:` 的链接属性以及危险 `style` 表达式（`expression(`/`url(`/`@import`）；发生改动的注解每条计 `+1`。

输出 JSON：
`{"ok":true,"workloads_kept":K,"stripped_host_escape":A,"blocked_privileges":B,"hardened_policies":H,"blocked_images":I,"redacted_secrets":R,"sanitized_annotations":S,"config":{"workloads":[...]}}`

## 控制台插件构建审计（`audit`）

读取 `<dist_dir>/console-manifest.json`（含 `entry`、`schemaFile`、`modules`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_imports":[...],"unknown_permissions":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：目录下未在 `modules[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `schemaFile`），按字典序排列；
- `missing_files`：越界（含 `..` 或绝对路径）或不存在的模块文件与缺失的 `schemaFile`；
- `missing_imports`：引用不存在模块键的 `<from>-><to>`；
- `unknown_permissions`：模块 `permissions` 中未在 `schemaFile` 的 `allowedPermissions` 声明的 `<moduleId>:<perm>`；
- `sri_issues`：`core`/`plugin`/`shared` 模块缺少 SRI（`<id>:missing`）、使用非 `sha384`/`sha512` 弱算法（`<id>:weak`）或摘要不匹配文件内容（`<id>:mismatch`）；
- `cycles`：模块 `imports` 有向图中所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析每个已登记存在 JS/MJS 末尾 `//# sourceMappingURL=...`（支持带 query/hash 外链、带 charset 的 data URL Base64 内联、标准 v3 及 `sections` 分段索引 SourceMap），扫描 `sourcesContent` 中的硬编码凭据并反向定位 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
