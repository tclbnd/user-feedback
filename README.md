# swshield

PWA 应用清单与 Service Worker 路由策略抗越权/开放重定向/缓存投毒净化，以及预缓存发布目录（`precache-manifest.json` + 版本摘要对账 + 图标对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node swshield.mjs clean <pwa.json>
node swshield.mjs audit <dist_dir>
node swshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <pwa.json>`

输入 JSON 包含 `manifest` 与 `routes` 字段，输出 JSON：

```json
{
  "ok": true,
  "config": {},
  "scope_violations": [],
  "poison_vectors": [],
  "blocked_redirect": 0,
  "blocked_cache": 0,
  "blocked_xss": 0
}
```

净化规则：
- **作用域越权与开放重定向防护（`scope_violations` / `blocked_redirect`）**：
  - `manifest.scope` 必须为以单 `/` 开头、不含 `//`、`\`、`..` 路径段或空白控制字符（`\x00-\x20`/`\x7f`）的相对路径（缺失时默认 `"/"`）。若非法，将其重置为 `"/"`，记录 `"manifest.scope"` 到 `scope_violations`，`blocked_redirect += 1`。记规范化作用域前缀为 `scopePrefix`（若不以 `/` 结尾则补 `/` 仅用于前缀判定，根 `"/"` 匹配任意合法单斜杠路径）。
  - 同源作用域路径判定规则：原始字符串不得含 `\r`/`\n`/`\0`、反斜杠 `\`、协议头（如 `http:`/`https:`/`javascript:`/`data:`）或协议相对前缀 `//`；去首尾空白后必须以单 `/` 开头；将路径按 `/` 拆分不得含 `..` 越界段（任何含 `..` 路径段均视为越权违规）；规范路径（去掉 `?query`/`#hash` 后）必须等于规范 `scope` 或以 `scopePrefix` 开头。
  - `manifest.start_url`（若存在）必须满足同源作用域路径规则；违规重置为规范后的 `manifest.scope`，记录 `"manifest.start_url"` 并 `blocked_redirect += 1`。
  - `manifest.shortcuts`（若为数组）：逐项检查原始下标 `i` 的 `url`，不满足同源作用域路径规则时移除整条快捷入口，记录 `"shortcuts[" + i + "].url"` 并 `blocked_redirect += 1`。
  - `manifest.share_target.action`（若存在）：不满足同源作用域路径规则时删除 `action` 字段，记录 `"share_target.action"` 并 `blocked_redirect += 1`。
  - `manifest.icons`（若为数组）：逐项检查原始下标 `i` 的 `src`，仅允许满足无 `..`/`\`/`//`/控制字符的单斜杠相对路径，或安全公网 `https://` 地址（拒绝 `http://`、`data:`、`javascript:`、`file:`、`//`、含 `@` 凭据欺骗段，以及主机名为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]`）；违规移除整条图标，记录 `"icons[" + i + "].src"` 并 `blocked_redirect += 1`。
  - `routes`（若为数组）：每项含 `id` 及可选 `redirectTo` 字符串；若存在 `redirectTo` 且不满足同源作用域路径规则（含 CRLF/反斜杠/外站/跨作用域/`..`），删除 `redirectTo` 字段，记录 `"route:" + id` 并 `blocked_redirect += 1`。
  - `scope_violations` 去重按字典序升序输出。
- **Service Worker 缓存投毒与策略纠偏（`poison_vectors` / `blocked_cache`）**：
  - 遍历 `routes` 中每条路由 `{ id, pattern, strategy, cacheName, varyHeaders, allowOpaque, maxAgeSeconds }`：
    - **敏感路径禁缓存**：将 `pattern` 小写化并压缩连续 `/` 后，若包含 `/auth`、`/login`、`/oauth`、`/session`、`/token`、`/admin`、`/api/private` 之一且 `strategy !== "NetworkOnly"`，强制改写 `strategy = "NetworkOnly"`，记录 `id + ":sensitive_cache"`，`blocked_cache += 1`。
    - **不透明响应拦截**：若 `allowOpaque === true` 且当前 `strategy !== "NetworkOnly"`，强制改写 `allowOpaque = false`，记录 `id + ":opaque_cache"`，`blocked_cache += 1`。
    - **危险转发 Vary 头剔除**：若 `varyHeaders` 为数组，检查是否包含（大小写不敏感）`x-forwarded-host`、`x-original-url`、`x-rewrite-url`、`x-host`；剔除全部命中的危险头，每剔除一个 `blocked_cache += 1`，且有剔除时记录 `id + ":poison_vary_header"`。
    - **缓存名校验**：若 `cacheName` 存在且（非空字符串校验失败，或包含 `..`、`/`、`\`、空白控制字符），重置为 `"safe-" + id`，记录 `id + ":invalid_cache_name"`，`blocked_cache += 1`。
    - **TTL 钳位**：在当前 `strategy !== "NetworkOnly"` 且声明了 `maxAgeSeconds` 时，若非有限正数则重置为 `3600`，若 `> 86400` 则钳位为 `86400`；发生改写时记录 `id + ":unsafe_ttl"`，`blocked_cache += 1`。
    - **全站通配缓存优先降级**：若 `pattern` 去空白后为 `"*"`、`"/*"`、`"**"` 或 `"/**"` 且当前 `strategy === "CacheFirst"`，降级为 `"NetworkFirst"`，记录 `id + ":wildcard_cache_first"`，`blocked_cache += 1`。
  - `poison_vectors` 去重按字典序升序输出。
- **清单文案抗 XSS 净化（`blocked_xss`）**：
  - 清洗 `manifest.name`、`manifest.short_name`、`manifest.description` 及保留下来的 `manifest.shortcuts[*].name` / `manifest.shortcuts[*].description` 字符串字段：
    - 剥离所有 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`；
    - 整块剥离危险容器及其内部文本（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`）；
    - 剥离包含 `on*` 事件属性或危险协议（多轮 HTML 实体解码并去除空白控制字符后匹配 `javascript:`、`vbscript:`、`data:`、`file:`、`//`）的 HTML 标签；
    - 每拦截一处注释、危险容器或恶意标签计入 `blocked_xss`。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/precache-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.css`/`.json`/`.webmanifest`/`.map` 文件，输出 JSON：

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

`precache-manifest.json` 结构包含：
- `swEntry`: `{ "file": "assets/sw.js", "integrity": "..." }`
- `webManifest`: `"assets/app.webmanifest"`（可选）
- `precache`: `{ "<cacheKey>": { "file": "assets/...", "revision": "sha256:...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`
- `runtimeChunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.css`/`.json`/`.webmanifest` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `swEntry.file`、`webManifest`、`precache[*].file`、`runtimeChunks[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `swEntry.file`（`entry: "swEntry"`）、`webManifest`（`entry: "webManifest"`）、`precache[k].file`、`runtimeChunks[k].file` 对应物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `precache[k].imports[]` 或 `runtimeChunks[k].imports[]` 中某键既不在 `precache` 也不在 `runtimeChunks` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 对每个 `precache[k]`：若声明了 `revision` 字符串以 `sha256:` 开头且其 `file` 物理存在，校验文件实际 SHA-256 小写十六进制；不一致时记 `{"entry": k, "ref": revision, "reason": "revision_mismatch"}`；
  - 若 `webManifest` 存在且可解析为 JSON，检查其 `icons[*].src`：凡为本地相对路径或 `/...` 路径（去掉前导 `/` 后）在 `<dist_dir>` 下不存在对应文件时，记 `{"entry": "webManifest", "ref": src, "reason": "missing_icon"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `swEntry`、所有 `precache[k]` 与所有 `runtimeChunks[k]`：若声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且对应文件存在，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `swEntry`、所有 `precache[k]` 以及 `isCritical === true` 的 `runtimeChunks[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `precache` 与 `runtimeChunks` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node swshield.mjs bench` 执行大规模配置净化与预缓存发布目录审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
