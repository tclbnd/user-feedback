# postguard

第三方嵌入式内容卡片（JSON-LD / oEmbed / OpenGraph）安全净化与前端 SSR 发布路由清单（`routes-manifest.json` + SourceMap）审计工具。

## 命令入口

```bash
node postguard.mjs sanitize <card.json>
node postguard.mjs routeaudit <dist_dir>
node postguard.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `sanitize <card.json>`

输入 JSON 卡片（可含 `url`, `thumbnail_url`, `author_url`, `json_ld`, `embed_html`），输出 JSON：

```json
{
  "ok": true,
  "url": "...",
  "thumbnail_url": "...",
  "author_url": "...",
  "json_ld_script": "<script type=\"application/ld+json\">...</script>",
  "embed_html": "...",
  "blocked_xss": 0,
  "blocked_ssrf": 0
}
```

- **外链与内网 SSRF 拦截（`url`, `thumbnail_url`, `author_url`）**：
  - 循环解码 HTML 实体并剥离 ASCII 控制字符与空白；
  - 仅允许 `http:` 或 `https:` 绝对地址（拒绝 `javascript:`/`vbscript:`/`data:`/`file:`/`blob:` 及协议相对 `//...`，不合法置空 `""` 并计入 `blocked_xss`）；
  - 解析主机名（去方括号、小写、去尾部点号），拦截全部本地环回、未指定地址、云元数据与私网地址：`localhost`、`*.localhost`、`127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`0.0.0.0`、以及 IPv6 `::1`、`::`、`::ffff:127.*`/`10.*`/`169.254.*`/`192.168.*`/`172.16-31.*`、`fc*`/`fd*`/`fe80:*`；命中置空 `""` 并计入 `blocked_ssrf`。
- **JSON-LD 防逃逸与原型链清理（`json_ld_script`）**：
  - 递归清理所有对象的 `__proto__`、`constructor`、`prototype` 键（每次命中计入 `blocked_xss`）；
  - 顶层 `@context` 必须为 `"https://schema.org"` 或 `"http://schema.org"`，否则重置为 `"https://schema.org"` 并计入 `blocked_xss`；
  - 序列化为 JSON 时必须转义 `<` → `\u003c`、`>` → `\u003e`、`&` → `\u0026`、U+2028 → `\u2028`、U+2029 → `\u2029`（若原文含 `</script`、`<!--`、`-->` 或行分隔符计入 `blocked_xss`），外层包裹 `<script type="application/ld+json">...</script>`。
- **oEmbed 富文本卡片净化（`embed_html`）**：
  - 仅保留白名单标签：`div`, `p`, `span`, `a`, `img`, `blockquote`, `strong`, `em`, `br`, `iframe`；
  - `script`, `style`, `svg`, `math`, `object`, `embed`, `noscript`, `template`, `form`, `textarea`, `title`, `xmp` 连同内部内容整体丢弃并计入 `blocked_xss`；
  - `<iframe>` 的 `src` 仅允许以 `https://player.vimeo.com/` 或 `https://www.youtube-nocookie.com/` 开头（否则整个 `<iframe>` 连同内部文本移除并计入 `blocked_xss`）；放行时强制输出 `sandbox="allow-scripts allow-same-origin"`，剥离 `srcdoc`、`on*` 及危险属性；
  - `a[href]` 与 `img[src]` 须通过上述同样安全协议与私网 SSRF 校验，重复属性若任一危险则整体丢弃；移除所有 `on*`、`style`、`srcdoc`、`formaction` 等危险属性与注释。

### 2. `routeaudit <dist_dir>`

审计 `<dist_dir>/routes-manifest.json`（及可选 `headers-manifest.json`）与全部 `.js`/`.mjs`/`.map` 文件，输出 JSON：

```json
{
  "ok": true,
  "open_redirects": [],
  "header_issues": [],
  "secret_findings": []
}
```

- **`open_redirects`**：扫描 `redirects[]`（每项含 `source`, `destination`）：
  - 若 `destination` 经去空白/实体清洗后，以动态捕获参数开头（`^:[^/]+`）、以协议相对动态目标开头（`^//`）、以动态外部主机开头（`^https?://:[^/]+`）或含危险协议（`javascript:`/`data:`/`vbscript:`），记录 `{"source": ..., "destination": ..., "reason": "dynamic_host_or_scheme"}`；按 `(source, destination)` 排序。
- **`header_issues`**：合并 `routes-manifest.json` 的 `headers[]` 与 `headers-manifest.json` 的 `headers[]`（每项含 `source` 与 `headers: [{key, value}]`，key 大小写不敏感）：
  - 若同一规则同时存在 `Access-Control-Allow-Origin: *` 与 `Access-Control-Allow-Credentials: true`，记录 `{"source": ..., "issue": "cors_wildcard_credentials"}`；
  - 若规则的 `Content-Security-Policy` 值包含 `'unsafe-eval'` 或 `'unsafe-inline'`（大小写不敏感），记录 `{"source": ..., "issue": "weak_csp"}`；
  - 若存在全局规则（`source === "/(.*)"` 或 `"/*"`）但未设置 `X-Content-Type-Options: nosniff`，记录 `{"source": ..., "issue": "missing_nosniff"}`；
  - 去重后按 `(source, issue)` 排序。
- **`secret_findings`**：扫描全部 `.js`/`.mjs` 的外链 `.map`、内联 `data:application/json;base64,...` 以及分段 Index Map (`sections`)，用完整 Base64-VLQ（含负数增量）定位 `aws_key`、`github_token`、`private_key`、`bearer_secret` 的精确 `gen_line`、`gen_col`（1-based）；按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node postguard.mjs bench` 运行大规模卡片净化与路由清单审计压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
