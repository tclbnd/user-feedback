# vttshield

WebVTT 字幕样式与 Cue 富文本抗 XSS/CSS 注入净化及视频播放器发布清单（`player-manifest.json` + `.m3u8` + SRI + SourceMap）审计工具。

## 命令入口

```bash
node vttshield.mjs clean <input.vtt>
node vttshield.mjs audit <dist_dir>
node vttshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <input.vtt>`

输出 JSON：

```json
{
  "ok": true,
  "vtt": "WEBVTT\n...",
  "cues": 0,
  "blocked_style": 0,
  "blocked_xss": 0
}
```

- **文档头与块结构**：
  - 去除首行 UTF-8 BOM 并统一换行符为 `\n`；输出以 `WEBVTT` 起头；
  - 丢弃全部 `NOTE` 注释块与 `REGION` 块（不计入 `cues`）。
- **`STYLE` 块 CSS 净化（违规项计入 `blocked_style`）**：
  - 先剥离全部 CSS 注释 `/* ... */`；
  - 禁止一切 `@` 规则（如 `@import`、`@font-face`、`@keyframes`），整条丢弃并计入 `blocked_style`；
  - 选择器仅允许 `::cue` 或 `::cue(<inner>)`，其中 `<inner>` 仅允许白名单标签名 `b|i|u|c|v|lang|ruby|rt` 或合法类选择器 `\.[a-zA-Z][a-zA-Z0-9_-]{0,31}`（最多可连写，不含空格/属性选择器/伪类/组合符）；非法规则整块丢弃并计入 `blocked_style`；
  - 声明属性名与属性值须先完整解码 CSS 反斜杠转义（含 `\0` 剔除、1–6 位十六进制码点及可选尾随空白；超出 Unicode 范围 `> 0x10FFFF` 的码点替换为 `\uFFFD` 且不得抛异常）；
  - 仅放行安全属性白名单：`color`、`background-color`、`opacity`、`font-size`、`font-weight`、`font-style`、`text-decoration`、`text-shadow`、`white-space`；
  - 任何属性名不在白名单，或解码后值包含 `url(`、`expression(`、`behavior`、`-moz-binding`、`javascript:`、`vbscript:`、`data:`、`@import`、`</style`、`{`、`}`、`<!--`、`-->`，一律丢弃该声明并计入 `blocked_style`；若规则清洗后无剩余合法声明，则整条规则丢弃。
- **Cue 时间轴与正文净化（违规项计入 `blocked_xss`）**：
  - 合法时间轴格式为 `(?:HH:)?MM:SS.mmm --> (?:HH:)?MM:SS.mmm`，其后可选的 cue 设置仅放行 `vertical:(rl|lr)`、`line:(-?\d+%?)`、`position:(\d+%)`、`size:(\d+%)`、`align:(start|center|end|left|right)`，其余非法或未知设置键须剥离并计入 `blocked_xss`；
  - 危险容器标签（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`）无论大小写或嵌套，连同其内部正文整体丢弃并计入 `blocked_xss`；HTML 注释 `<!-- ... -->` 与处理指令 `<? ... ?>` 整体剥离并计入 `blocked_xss`；
  - 对非标签文本内容进行多轮 HTML 实体解码并剥离控制字符后，若还原出 `<script`/`<iframe`/`<svg`/`<img`/`javascript:`/`on\w+=` 等危险载荷，须拦截净化并计入 `blocked_xss`，最终安全正文中的 `<`、`>`、`&` 按实体安全转义；
  - Cue 仅放行标准 WebVTT 行内标记：
    - 简单标记：`<b>`、`<i>`、`<u>`、`<ruby>`、`<rt>` 及对应闭合标签（不得带任何属性；若带属性须剥离属性并计入 `blocked_xss`）；
    - 类标记：`<c.cls1.cls2>` 及 `</c>`，每个类名须满足 `^[a-zA-Z][a-zA-Z0-9_-]{0,31}$`（非法类名过滤并计入 `blocked_xss`）；
    - 说话人标记：`<v Speaker>` 及 `</v>`，提取说话人文本前先多轮实体解码，剔除 `<>"'&`、控制字符及 `on\w+=`/`javascript:` 等注入段（若有剔除计入 `blocked_xss`）；
    - 语言标记：`<lang xx-YY>` 及 `</lang>`，语言值仅允许 `^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$`；
    - 合法时间戳标记 `<(?:HH:)?MM:SS.mmm>`；
  - 其余所有非白名单 HTML 标签（如 `<a>`、`<img>`、`<div>` 等）一律剥离标签壳并计入 `blocked_xss`。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/player-manifest.json`、`assets/` 目录及关联 `.js`/`.mjs`/`.vtt`/`.m3u8`/`.map` 文件，输出 JSON：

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

`player-manifest.json` 结构包含：
- `playerEntry`: `{ "file": "assets/...", "integrity": "..." }`
- `chunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`
- `tracks`: `[ { "id": "...", "file": "assets/..." } ]`
- `playlists`: `[ { "id": "...", "file": "assets/..." } ]`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.vtt`/`.m3u8` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `playerEntry.file`、`chunks[*].file`、`tracks[*].file`、`playlists[*].file` 或任意已登记 `.m3u8` 播放列表引用的，字典序升序输出；
- **`broken_refs`**：
  - `playerEntry.file`、`chunks[k].file`、`tracks[i].file`、`playlists[i].file` 指向物理文件不存在时，记录 `{"entry": keyOrId, "ref": path, "reason": "missing_file"}`（`playerEntry` 的 `entry` 固定为 `"playerEntry"`）；
  - `chunks[k].imports[]` 中某键不在 `chunks` 对象中时，记录 `{"entry": k, "ref": depKey, "reason": "missing_key"}`；
  - 扫描每个存在的已登记 `.m3u8` 文件中的非空非 `#` 注释行（忽略以 `http://`/`https://` 开头的远端 URI），按相对该 `.m3u8` 所在目录解析路径，若物理文件不存在则记录 `{"entry": playlistId, "ref": rawLine, "reason": "missing_segment"}`；
  - 去重后按 `(entry, ref, reason)` 字典序排序。
- **`sri_failures`**：
  - 对 `playerEntry` 及每个 `chunks[k]`：若声明了 `integrity`（格式 `(sha256|sha384|sha512)-<base64>`）且对应物理文件存在，计算真实哈希，不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `playerEntry` 及所有 `isCritical === true` 的 chunk：必须具备合法的 `sha384-` 或 `sha512-` 强摘要，若缺失、格式非法或仅用弱算法 `sha256-`，记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 按 `(entry, reason)` 排序。
- **`import_cycles`**：基于 `chunks` 的 `imports` 构造有向图，提取全部去重简单有向环，每个环规范旋转为字典序最小键开头并闭合收尾（如 `["a", "b", "a"]`），整体按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持外链 `.map` 剥离 `?query`/`#hash`，以及内联 `data:application/json(;charset=...)?;base64,...`），支持标准 v3 与分段 Index Map（`sections` 含 `offset: {line, column}`）以及 `sourceRoot` 与 `sources[i]` 拼接，完整 Base64-VLQ（含负数增量）定位 `sourcesContent` 中的硬编码凭据：
  - `aws_key`: `AKIA[0-9A-Z]{16}`
  - `github_token`: `ghp_[A-Za-z0-9]{20,}`
  - `stripe_key`: `sk_live_[A-Za-z0-9]{16,}`
  - `private_key`: `-----BEGIN [A-Z ]*PRIVATE KEY-----`
  - 每条记录输出 `{"gen_file", "kind", "gen_line", "gen_col", "orig_source", "orig_line"}`（`gen_line`/`gen_col`/`orig_line` 均为 1-based；同一源码行命中多段映射时取匹配该源码行的最小生成列映射点，不得把源码列差直接误加到生成列），去重后按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node vttshield.mjs bench` 执行大规模字幕净化与播放器发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
