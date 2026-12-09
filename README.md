# cspbox

微前端基座 Iframe 沙箱 / Permissions-Policy / `postMessage` 跨域消息抗逃逸净化，以及微应用发布清单（`microapp-manifest.json` + 挂载点对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node cspbox.mjs clean <sandbox.json>
node cspbox.mjs audit <dist_dir>
node cspbox.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <sandbox.json>`

输入 JSON 包含 `hostOrigin`、`iframes`、`messageRoutes` 与可选 `permissionsPolicy`，输出 JSON：

```json
{
  "ok": true,
  "config": {},
  "sandbox_violations": [],
  "blocked_escape": 0,
  "blocked_origin": 0,
  "blocked_xss": 0
}
```

净化规则：
- **严格公网 Origin 校验规则**：经去首尾空白后必须严格匹配 `^https://([^/?#@\s]+)$`（无路径/查询/锚点/通配 `*`/`@` 凭据段），且主机名不得为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]` 或包含 `*`。
- **Iframe 沙箱逃逸与权限策略（`sandbox_violations` / `blocked_escape` / `blocked_origin` / `blocked_xss`）**：
  - 合法安全沙箱令牌白名单：`allow-scripts`、`allow-same-origin`、`allow-forms`、`allow-popups`、`allow-downloads`、`allow-modals`、`allow-top-navigation-by-user-activation`。
  - 对每个 `iframes[i]`（含 `id`）：
    - `sandbox`（字符串数组，小写去空白去重）：凡出现 `allow-top-navigation`、`allow-popups-to-escape-sandbox` 或不在白名单中的令牌，逐个剔除并 `blocked_escape += 1`，有剔除记 `id + ":unsafe_sandbox_token"`；
    - 若保留后的 `sandbox` 同时包含 `allow-scripts` 与 `allow-same-origin`，强制移除 `allow-same-origin`，`blocked_escape += 1`，记 `id + ":scripts_same_origin_escape"`；
    - `allow`（特性策略条目数组，每项如 `"camera *"` 或 `"clipboard-read 'self'"`）：对敏感高危特性集合（`camera`、`microphone`、`geolocation`、`usb`、`serial`、`hid`、`payment`、`publickey-credentials-get`、`display-capture`），除 `'none'` 或 `'self'` 外凡包含 `*` 或任意外站源，整项改写为 `<feature> 'none'`，`blocked_escape += 1`，记 `id + ":sensitive_feature_delegation"`；
    - `src`（若存在字符串）：仅允许无 `..`/`\`/`//`/控制字符的单斜杠相对路径，或安全公网 `https://` URL（主机名规则同上且无 `@` 凭据段）；违规删除 `src` 字段，`blocked_origin += 1`，记 `id + ":unsafe_src"`；
    - `srcdoc`（若存在字符串）：单遍线性剥离 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`，整块剥离危险容器及其内容（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`、`base`、`meta`），剥离含 `on*` 事件属性或危险协议（多轮实体解码与去空白控制字符后匹配 `javascript:`、`vbscript:`、`data:`、`file:`、`blob:`、`//`）的标签，每拦截一处 `blocked_xss += 1`。
- **跨域消息路由 `messageRoutes[]`（`blocked_origin`）**：
  - 每项 `{ id, targetOrigin, allowedOrigins, allowWildcard }`：
    - `targetOrigin` 不符合严格公网 Origin 规则时，重置为 `hostOrigin`，`blocked_origin += 1`，记 `route:${id}:unsafe_target_origin`；
    - `allowedOrigins`（数组）：剔除所有不符合严格公网 Origin 规则的项，每剔除一项 `blocked_origin += 1`，有剔除记 `route:${id}:unsafe_allowed_origin`；
    - 若 `allowWildcard === true`，强制置为 `false`，`blocked_origin += 1`，记 `route:${id}:wildcard_enabled`。
- **全局 `permissionsPolicy`（`blocked_escape`）**：
  - 对每个位于敏感高危特性集合内的键：检查其策略值数组，仅允许 `'none'`、`'self'` 或严格公网 `https://` Origin；剔除所有违规项（如 `*`、`http://...`、`https://127.0.0.1`），每剔除一项 `blocked_escape += 1`，有剔除记 `policy:${feature}`；若该键数组被清空则置为 `["'none'"]`。
- `sandbox_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/microapp-manifest.json`、`assets/` 目录与 `.js`/`.mjs`/`.css`/`.json`/`.map` 文件，输出 JSON：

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

`microapp-manifest.json` 结构包含：
- `shellEntry`: `{ "file": "assets/shell.js", "integrity": "..." }`
- `mountPoints`: `["#app-main", "#app-sidebar", ...]`（可选）
- `apps`: `{ "<appId>": { "entry": "assets/...", "styles": ["assets/..."], "containerSelector": "#app-main", "sharedDeps": [...], "integrity": "..." } }`
- `shared`: `{ "<depKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.css`/`.json` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `shellEntry.file`、`apps[*].entry`、`apps[*].styles[]`、`shared[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `shellEntry.file`（`entry: "shellEntry"`）、`apps[id].entry`、`apps[id].styles[]`、`shared[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `apps[id].sharedDeps[]` 或 `shared[k].imports[]` 中某键既不在 `apps` 也不在 `shared` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若顶层存在 `mountPoints` 数组且 `apps[id].containerSelector` 不在 `mountPoints` 中，记 `{"entry": id, "ref": selector, "reason": "invalid_mount"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `shellEntry`、所有 `apps[id]`（检查 `entry`）与所有 `shared[k]`（检查 `file`）：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `shellEntry`、所有 `apps[id]` 及 `isCritical === true` 的 `shared[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `apps`（`sharedDeps`）与 `shared`（`imports`）构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node cspbox.mjs bench` 执行大规模微前端沙箱配置净化与微应用发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
