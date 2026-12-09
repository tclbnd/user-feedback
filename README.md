# pdfshield

服务端 HTML-to-PDF 文档导出模板抗 SSRF 外链抓取/PDF 动作注入/XSS 净化，以及报告模板发布目录（`report-manifest.json` + 局部模板与字体对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node pdfshield.mjs clean <template.json>
node pdfshield.mjs audit <dist_dir>
node pdfshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <template.json>`

输入 JSON 包含 `metadata`、`styles`（CSS 字符串数组）、`html`（字符串）与可选 `assets`（资源声明数组），输出 JSON：

```json
{
  "ok": true,
  "template": {},
  "pdf_violations": [],
  "blocked_ssrf": 0,
  "blocked_action": 0,
  "blocked_xss": 0
}
```

净化规则：
- **安全资源 URL 规则**：
  - 允许不含 `..`、`\`、`//`、控制字符的站内路径（以单 `/` 开头，或以 `assets/`、`static/` 开头的相对路径）；
  - 或严格公网 `https://` URL（拒绝 `http://`、`file://`、`ftp://`、`gopher://`、`php://`、`dict://`、`data:`、`javascript:`、`vbscript:`、`//`、`@` 凭据欺骗段，以及主机名为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]`）。
- **PDF 危险动作与脚本元数据阻断（`pdf_violations` / `blocked_action`）**：
  - 顶层 `metadata` 若含 `openAction`、`launch`、`additionalActions`、`js`、`javascript` 任一非空字段，删除该字段，`blocked_action += 1`，记 `"meta:" + key`。
  - 递归遍历 `metadata.custom`（若为对象）：危险关键字集合 `javascript`、`js`、`launch`、`openaction`、`aa`、`uri`、`gotor`、`submitform`、`importdata`、`rendition`、`richmedia`；凡键名（去掉前导 `/` 并小写）命中该集合，或字符串值包含（大小写不敏感）`/javascript`、`/js`、`/launch`、`/openaction`、`/submitform`、`/importdata`，删除该键，`blocked_action += 1`，记 `"meta.custom:" + dottedPath`。
  - 清洗 `metadata.title` 与 `metadata.author`：若包含控制字符（`\x00-\x1f`/`\x7f`）或上述 `/JavaScript`/`/Launch`/`/OpenAction`/`/SubmitForm`/`/ImportData` 标记，剥离这些片段，`blocked_action += 1`，记 `"meta:" + field + ":sanitized"`。
- **服务端请求伪造与样式净化（`blocked_ssrf` / `blocked_xss`）**：
  - `assets[]`（每项 `{ id, url, kind }`）：若 `url` 不符合安全资源 URL 规则，移除该项，`blocked_ssrf += 1`，记 `"asset:" + id`。
  - `styles[]`（第 `i` 段 CSS 字符串）：
    - 先剥离所有 CSS 注释 `/* ... */`；
    - 检查全部 `@import ...;`（支持 `@import url(...)` 与 `@import "..."` / `'...'`）：若引用 URL 不符合安全资源 URL 规则，移除整条 `@import` 规则，`blocked_ssrf += 1`，记 `"style[" + i + "]:ssrf"`；
    - 检查全部 `url(...)`：若括号内 URL（去掉引号与空白后）不符合安全资源 URL 规则，将该 `url(...)` 替换为 `none`，`blocked_ssrf += 1`，记 `"style[" + i + "]:ssrf"`；
    - 检查危险执行声明（包含 `expression(`、`-moz-binding`、`behavior:`，大小写不敏感）：移除包含该模式的单条 CSS 声明，`blocked_xss += 1`，记 `"style[" + i + "]:css_exec"`。
- **模板 HTML 抗 SSRF 与 XSS 净化（`blocked_ssrf` / `blocked_xss`）**：
  - 单遍线性扫描 `html`：
    - 剥离 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`，每处 `blocked_xss += 1`；
    - 整块剥离危险容器及其内容（`script`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`、`base`、`meta`、`applet`），每处 `blocked_xss += 1`；
    - 对 `<link>`、`<img>`、`<source>`、`<audio>`、`<video>` 标签的 `href`/`src` 属性：经多轮实体解码并去空白控制字符后，若为 `javascript:`/`vbscript:`/`data:` 归类为 XSS（剥离标签、`blocked_xss += 1`），否则若不符合安全资源 URL 规则（如 `file://`/内网 IP/`http://`/`//`）则剥离该标签、`blocked_ssrf += 1` 并记 `"html:ssrf_tag"`；
    - 对其他 HTML 标签：凡含 `on*` 事件属性或危险协议（多轮实体解码+去空白控制字符后匹配 `javascript:`、`vbscript:`、`data:`、`file:`、`//`），剥离该标签并 `blocked_xss += 1`。
- `pdf_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/report-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.css`/`.html`/`.json`/`.woff2`/`.map` 文件，输出 JSON：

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

`report-manifest.json` 结构包含：
- `rendererEntry`: `{ "file": "assets/renderer.js", "integrity": "..." }`
- `templates`: `{ "<tplId>": { "file": "assets/...", "partials": [...], "fonts": ["assets/..."], "integrity": "..." } }`
- `partials`: `{ "<pKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.css`/`.html`/`.json`/`.woff2` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `rendererEntry.file`、`templates[*].file`、`templates[*].fonts[]`、`partials[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `rendererEntry.file`（`entry: "rendererEntry"`）、`templates[id].file`、`templates[id].fonts[]`、`partials[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `templates[id].partials[]` 或 `partials[k].imports[]` 中某键既不在 `templates` 也不在 `partials` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `rendererEntry`、所有 `templates[id]` 与所有 `partials[k]`：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `rendererEntry`、所有 `templates[id]` 及 `isCritical === true` 的 `partials[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `templates`（`partials`）与 `partials`（`imports`）构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node pdfshield.mjs bench` 执行大规模报表导出模板净化与构建清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
