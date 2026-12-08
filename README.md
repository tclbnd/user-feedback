# dompurix

HTML5 表单抗 DOM Clobbering 与变异 XSS 安全净化及 Vite 构建清单（`manifest.json` + SRI + SourceMap）审计工具。

## 命令入口

```bash
node dompurix.mjs clean <input.html>
node dompurix.mjs viteaudit <dist_dir>
node dompurix.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <input.html>`

输出 JSON：

```json
{
  "ok": true,
  "html": "...",
  "blocked_clobber": 0,
  "blocked_xss": 0
}
```

- **DOM Clobbering 拦截（计入 `blocked_clobber`）**：
  - 所有标签上的 `id` 与 `name` 属性须先解码实体，满足 `^[a-z][a-z0-9_-]{0,48}$`（大小写不敏感查保留表），且不得命中全局保留名：`location`, `document`, `window`, `top`, `parent`, `self`, `cookie`, `domain`, `body`, `head`, `scripts`, `forms`, `anchors`, `images`, `embeds`, `links`, `defaultview`, `currentscript`, `implementation`, `url`, `baseuri`, `createelement`, `getelementbyid`, `constructor`, `__proto__`, `prototype`, `tostring`, `valueof`；
  - 位于 `<form>` 内部任意子元素上的 `name` 属性还不得命中表单原生属性名：`action`, `submit`, `reset`, `method`, `elements`, `attributes`, `nodename`, `parentnode`, `length`；
  - 同一文档内重复出现的 `id` 仅保留第一次出现的合法 `id`，后续重复 `id` 一律剥离并计入 `blocked_clobber`。
- **mXSS 与危险内容净化（计入 `blocked_xss`）**：
  - 仅放行安全白名单标签：`div`, `section`, `article`, `p`, `span`, `br`, `hr`, `b`, `strong`, `i`, `em`, `u`, `ul`, `ol`, `li`, `a`, `img`, `form`, `label`, `input`, `select`, `option`, `button`, `code`, `pre`, `table`, `thead`, `tbody`, `tr`, `th`, `td`, `h1`-`h6`；
  - 危险容器标签（`script`, `style`, `iframe`, `object`, `embed`, `svg`, `math`, `noscript`, `template`, `textarea`, `title`, `xmp`, `listing`, `plaintext`）须连同全部内部文本整体丢弃并计入 `blocked_xss`；
  - 注释 `<!-- ... -->` 与处理指令 `<? ... ?>` 整体剥离并计入 `blocked_xss`；
  - 全部 `on*` 事件属性、`style`、`srcdoc`、`formaction`、`xlink:href`、`ping`、`autofocus`、`background` 等危险属性一律移除并计入 `blocked_xss`；
  - `<input>` 的 `type` 仅允许 `text`, `email`, `number`, `checkbox`, `radio`, `search`, `url`, `tel`, `date`, `submit`；其它类型（如 `file`, `image`）须移除该属性并计入 `blocked_xss`；
  - `<form>` 的 `method` 仅允许 `get` 或 `post`；
  - URL 属性（`a[href]`, `img[src]`, `form[action]`）经多轮 HTML 实体解码并去除 ASCII 控制字符与空白后，仅允许 `https:`、`http:`、`mailto:` 或单斜杠相对路径 `/...`（拒绝协议相对 `//...` 及 `javascript:`/`vbscript:`/`data:`/`file:`/`blob:`）；同一标签存在重复同名 URL 属性时，只要任一值危险则整属性丢弃；
  - 白名单属性仅保留上述安全 `id`/`name`/URL、`a[title]`、`img[alt]`、`label[for]`（同安全 id 规则）、`input[type|value|placeholder]`、`button[type]`（仅 `button`|`submit`）、`option[value]`、`form[method]` 以及 `class`（仅 `[a-zA-Z0-9_\- ]+`）。

### 2. `viteaudit <dist_dir>`

审计 `<dist_dir>/manifest.json`、`assets/` 目录及全部 `.js`/`.mjs`/`.map` 文件，输出 JSON：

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

- **`orphan_assets`**：扫描 `<dist_dir>/assets/`（递归）下所有 `.js`/`.mjs`/`.css` 文件（相对 `<dist_dir>` 正斜杠路径），凡未在 `manifest.json` 任何条目的 `file` 或 `css` 列表中引用的，按字典序升序输出；
- **`broken_refs`**：遍历 `manifest.json` 所有条目：
  - 若 `file` 或 `css[]` 指向的文件在 `<dist_dir>` 下不存在，记录 `{"entry": key, "ref": path, "reason": "missing_file"}`；
  - 若 `imports[]` 或 `dynamicImports[]` 中某个键在 `manifest.json` 中不存在，记录 `{"entry": key, "ref": depKey, "reason": "missing_key"}`；
  - 去重后按 `(entry, ref, reason)` 字典序排序。
- **`sri_failures`**：
  - 若条目声明了 `integrity`（格式 `(sha256|sha384|sha512)-<base64>`）且对应物理文件存在，计算文件真实摘要；不匹配则记录 `{"entry": key, "file": entry.file, "reason": "mismatch"}`；
  - 若条目 `isEntry === true`，必须具备有效的 `sha384-` 或 `sha512-` 摘要；若缺失 `integrity`、格式非法或仅使用弱算法 `sha256-`，记录 `{"entry": key, "file": entry.file, "reason": "weak_or_missing_sri"}`；
  - 按 `(entry, reason)` 排序。
- **`import_cycles`**：基于 `manifest.json` 各条目的静态 `imports` 构造有向图，提取全部去重简单有向环，每个环规范旋转为字典序最小键名开头并闭合收尾（如 `["a", "b", "a"]`），整体按字典序升序。
- **`secret_findings`**：扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的外链 `.map` 与内联 `data:application/json;base64,...` 源码映射（支持标准 v3 与分段 Index Map `sections`），完整 Base64-VLQ（含负数增量）定位 `aws_key`、`github_token`、`private_key`、`bearer_secret` 的精确 `gen_line`、`gen_col`（1-based）；按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node dompurix.mjs bench` 执行大规模表单净化与发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
