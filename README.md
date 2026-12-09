# emlshield

HTML 邮件富文本抗跟踪像素/CSS 样式逃逸/条件注释/表单劫持净化及邮件模板发布清单（`email-manifest.json` + CID 对账 + SRI + SourceMap）审计工具。

## 命令入口

```bash
node emlshield.mjs clean <input.html>
node emlshield.mjs audit <dist_dir>
node emlshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <input.html>`

输出 JSON：

```json
{
  "ok": true,
  "html": "...",
  "blocked_trackers": 0,
  "blocked_xss": 0
}
```

- **跟踪像素与外链图片拦截（计入 `blocked_trackers`）**：
  - 任何 `<img>` 标签若满足以下任一特征，直接移除整个 `<img>` 元素并计入 `blocked_trackers`：
    1. `width` 或 `height` 属性（经实体解码后）数值 `<= 1`（如 `0`、`1`、`1px`、`0px`）；
    2. 内联 `style`（经 CSS 注释剥离与反斜杠转义解码后）包含 `display\s*:\s*none`、`opacity\s*:\s*0(?:\.0+)?(?:\s|;|$)` 或 `width\s*:\s*[01](?:px)?\b` / `height\s*:\s*[01](?:px)?\b`；
    3. `src` 为外链 `http:` / `https:` 且 URL 路径或查询串命中常见跟踪特征（`/pixel`、`/open`、`/beacon`、`utm_`、`track`、`.gif?`）；
    4. 存在非合法 `cid:` 且非 `https:` 的图片协议（如 `http:` 远端明文图、协议相对 `//...`）；其中 `cid:` 的标识符须满足 `^[a-zA-Z0-9._@-]{1,64}$`（非法 `cid:` 剥离 `src` 或移除图片并计入 `blocked_xss`）；`javascript:`/`vbscript:`/`data:`/`file:` 图片归类为危险协议计入 `blocked_xss` 并移除 `src`。
- **条件注释、危险容器与表单劫持拦截（计入 `blocked_xss`）**：
  - 所有 HTML 注释（含 Outlook 条件注释 `<!--[if ...] ... <![endif]-->`、异常闭合 `--!>`）及处理指令 `<? ... ?>` 整体移除并计入 `blocked_xss`；
  - 危险容器标签（`script`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`、`input`、`button`、`select`、`meta`、`link`、`base`）无论大小写或嵌套，连同内部文本整体丢弃并计入 `blocked_xss`；
  - `<style>` 块级样式须剥离注释、拒绝 `@import`/`@font-face`/`@keyframes` 等 `@` 规则，经完整 CSS 反斜杠转义解码（剔除 `\0`，`> 0x10FFFF` 安全替换为 `\uFFFD` 不得抛异常）后，仅保留安全属性白名单（`color`, `background-color`, `font-size`, `font-weight`, `font-style`, `text-align`, `text-decoration`, `line-height`, `padding`, `margin`, `border`, `border-radius`, `max-width`），任何不在白名单或含 `url(`/`expression(`/`behavior`/`-moz-binding`/`javascript:`/`data:`/`position`/`fixed`/`</style` 的声明丢弃并计入 `blocked_xss`；若清洗后无合法规则则移除 `<style>` 块；
  - 仅放行安全邮件白名单标签：`div`, `p`, `span`, `br`, `hr`, `b`, `strong`, `i`, `em`, `u`, `ul`, `ol`, `li`, `a`, `img`, `table`, `thead`, `tbody`, `tr`, `th`, `td`, `h1`-`h6`, `blockquote`, `pre`, `code`, `style`；非白名单标签剥离标签壳并计入 `blocked_xss`；
  - 所有 `on*` 事件属性、`srcdoc`、`formaction`、`background`、`ping`、`xlink:href` 一律剥离并计入 `blocked_xss`；
  - 内联 `style` 属性同上述 CSS 转义解码与安全属性白名单清洗（违规声明剥离并计入 `blocked_xss`）；
  - `a[href]` 经多轮 HTML 实体解码与去除 ASCII 控制字符空白后，仅放行 `https:`、`mailto:` 或单斜杠相对路径 `/...`（拒绝 `javascript:`、`vbscript:`、`data:`、`file:`、协议相对 `//...`）；同一标签重复同名 `href`/`src` 属性只要任一值危险则整属性丢弃并计入 `blocked_xss`；
  - 白名单属性仅保留上述安全 `a[href|title]`、`img[src|alt|width|height]`、`style`、`class`（`^[a-zA-Z0-9_\- ]+$`）、`td/th[colspan|rowspan|align]`、`table[cellpadding|cellspacing|border]`。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/email-manifest.json`、`assets/` 目录及全部 `.js`/`.mjs`/`.css`/`.html`/`.map` 文件，输出 JSON：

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

`email-manifest.json` 结构包含：
- `rendererEntry`: `{ "file": "assets/...", "integrity": "..." }`
- `templates`: `{ "<tplId>": { "html": "assets/...", "css": ["assets/..."], "cids": { "<cidName>": "assets/..." } } }`
- `chunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.css`/`.html` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `rendererEntry.file`、`templates[*].html`、`templates[*].css[]`、`templates[*].cids[*]`、`chunks[*].file` 引用的，字典序升序输出；
- **`broken_refs`**：
  - `rendererEntry.file`（`entry: "rendererEntry"`）、`templates[t].html`、`templates[t].css[]`、`templates[t].cids[cid]`、`chunks[k].file` 物理文件缺失时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `chunks[k].imports[]` 中某键不在 `chunks` 中时，记 `{"entry": k, "ref": depKey, "reason": "missing_key"}`；
  - 扫描每个存在的 `templates[t].html` 内所有 `src="cid:([^"]+)"` 引用，若该 `cid` 名未登记在 `templates[t].cids` 中，记 `{"entry": t, "ref": cidName, "reason": "missing_cid"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `rendererEntry` 与每个 `chunks[k]`：若声明合法 `integrity` 且物理文件存在，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `rendererEntry` 及所有 `isCritical === true` 的 `chunks[k]`：必须提供合法的 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：基于 `chunks` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，整体字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链与 `data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node emlshield.mjs bench` 执行大规模邮件正文净化与模板发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
