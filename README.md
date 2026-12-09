# hookguard

事件 Webhook 订阅与回调规则抗 SSRF/重定向绕过/头注入/弱签名/模板 XSS 净化，以及事件处理器发布目录（`hook-manifest.json` + 事件模式对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node hookguard.mjs clean <hooks.json>
node hookguard.mjs audit <dist_dir>
node hookguard.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <hooks.json>`

输入 JSON 包含 `subscriptions` 数组，每项含 `{ id, targetUrl, followRedirects, timeoutMs, signingAlg, signingSecret, headers, previewTemplate }`，输出 JSON：

```json
{
  "ok": true,
  "config": {},
  "hook_violations": [],
  "blocked_ssrf": 0,
  "blocked_header": 0,
  "blocked_signing": 0,
  "blocked_xss": 0
}
```

净化规则：
- **目标回调 SSRF、重定向与超时收敛（`blocked_ssrf`）**：
  - `targetUrl` 必须为严格公网 `https://` URL（无空白控制字符、无 `\`、无 `@` 凭据段，主机名不得为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]`）；违规移除整条订阅，计 `blocked_ssrf += 1`，记 `sub:${id}:unsafe_target_url`（移出的订阅不再进行后续字段计数）。
  - 对保留下来的订阅：
    - 若 `followRedirects === true`，强制置为 `false`，`blocked_ssrf += 1`，记 `sub:${id}:redirect_enabled`；
    - 若 `timeoutMs` 存在且非有限数或 `< 500` 则置 `500`，若 `> 10000` 则钳位为 `10000`；发生改写时 `blocked_ssrf += 1`，记 `sub:${id}:unsafe_timeout`。
- **自定义请求头 CRLF 与危险头净化（`blocked_header`）**：
  - 禁止自定义的受限头（大小写不敏感）：`host`、`x-forwarded-for`、`x-forwarded-host`、`x-real-ip`、`authorization`、`cookie`、`transfer-encoding`、`content-length`。
  - 遍历 `headers` 对象每个键值：凡键名命中受限头、键名或值包含 `\r`/`\n`/`\0`，删除该头，每删除一个 `blocked_header += 1`，有删除记 `sub:${id}:unsafe_header`。
- **强签名算法与密钥保护（`blocked_signing`）**：
  - 允许的强签名算法白名单：`HMAC-SHA256`、`HMAC-SHA384`、`HMAC-SHA512`、`Ed25519`；若 `signingAlg` 缺失或不在白名单内（如 `none`、`HMAC-MD5`、`HMAC-SHA1`），重置为 `"HMAC-SHA256"`，`blocked_signing += 1`，记 `sub:${id}:weak_signing_alg`。
  - 校验 `signingSecret`：若为以 `env:` 或 `vault:` 开头的密钥引用且后缀非空，直接放行；否则视为硬编码/无效密钥——若非字符串或长度 `< 32` 记 `weakSecret: true`，无论长短均将 `signingSecret` 替换为 `"***REDACTED***"`，`blocked_signing += 1`，记 `sub:${id}:unsafe_secret`。
- **回调预览模板抗 XSS 净化（`blocked_xss`）**：
  - 对字符串 `previewTemplate` 执行单遍线性清洗：剥离 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`，整块剥离危险容器（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`），剥离含 `on*` 事件属性或危险协议（多轮 HTML 实体解码并去空白控制字符后匹配 `javascript:`、`vbscript:`、`data:`、`file:`、`//`）的标签，每拦截一处 `blocked_xss += 1`。
- `hook_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/hook-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.json`/`.map` 文件，输出 JSON：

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

`hook-manifest.json` 结构包含：
- `dispatcherEntry`: `{ "file": "assets/dispatcher.js", "integrity": "..." }`
- `eventSchemaFile`: `"assets/events.json"`（可选，含 `events: ["order.created", ...]`）
- `handlers`: `{ "<hid>": { "file": "assets/...", "events": [...], "imports": [...], "integrity": "..." } }`
- `shared`: `{ "<sKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.json` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `dispatcherEntry.file`、`eventSchemaFile`、`handlers[*].file`、`shared[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `dispatcherEntry.file`（`entry: "dispatcherEntry"`）、`eventSchemaFile`（`entry: "eventSchemaFile"`）、`handlers[id].file`、`shared[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `handlers[id].imports[]` 或 `shared[k].imports[]` 中某键既不在 `handlers` 也不在 `shared` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若 `eventSchemaFile` 存在且可解析为 JSON 并含 `events` 数组，检查每个 `handlers[id].events[]`：凡不在 `events` 中的事件名记 `{"entry": id, "ref": ev, "reason": "unknown_event"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `dispatcherEntry`、所有 `handlers[id]` 与所有 `shared[k]`：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `dispatcherEntry`、所有 `handlers[id]` 及 `isCritical === true` 的 `shared[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `handlers` 与 `shared` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node hookguard.mjs bench` 执行大规模事件回调订阅配置净化与事件处理器发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
