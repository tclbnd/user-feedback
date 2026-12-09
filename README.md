# i18nshield

多语言 ICU MessageFormat 翻译包抗原型链污染/占位符注入/XSS 净化，以及国际化分片发布目录（`i18n-manifest.json` + 翻译键对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node i18nshield.mjs clean <bundle.json>
node i18nshield.mjs audit <dist_dir>
node i18nshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <bundle.json>`

输入 JSON 包含 `baseLocale`、`locales`（`{ "<loc>": { "<key>": "<msg>" } }`）以及可选 `fallbacks`（`{ "<loc>": "<targetLoc>" }`），输出 JSON：

```json
{
  "ok": true,
  "bundle": {},
  "blocked_proto": 0,
  "blocked_icu": 0,
  "blocked_xss": 0,
  "fallback_cycles": [],
  "missing_keys": {}
}
```

净化规则：
- **原型链键污染与非法 Locale 阻断（`blocked_proto`）**：
  - 原型敏感词集合：`__proto__`、`constructor`、`prototype`、`toString`、`valueOf`、`__defineGetter__`、`__defineSetter__`、`__lookupGetter__`、`__lookupSetter__`。
  - 校验 `locales` 的每个顶层语言标识：必须匹配 `^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$` 且不得命中原型敏感词；不合法语言标识整组移除并 `blocked_proto += 1`。
  - 校验每个合法语言包中的所有翻译键：若键名本身或其按 `.` 拆分的任意段命中原型敏感词，移除该键并 `blocked_proto += 1`。
- **ICU MessageFormat 占位符与深度安全校验（`blocked_icu`）**：
  - 对每条保留下来的字符串消息执行 ICU 花括号解析（单引号转义规则：`''` 表示字面单引号；`'...'` 在包含 `{` 或 `}` 时开启字面量引号段直到配对的 `'`，引号段内的 `{`/`}` 不作为语法边界）：
    - 花括号必须严格配对且嵌套深度 `<= 4`；
    - 每个 `{param}` 或 `{param, type, ...}` 表达式的参数名必须匹配 `^[A-Za-z][A-Za-z0-9_]{0,31}$` 且不得命中原型敏感词；若带有格式类型，仅允许 `plural`、`select`、`selectordinal`、`number`、`date`、`time`；
    - 单条消息内的占位符总数（含嵌套占位符）不得超过 `16` 个；
    - 对于非 `baseLocale` 语言包中的键：若 `baseLocale` 中也存在该键且基准消息语法合法，则译文中提取出的占位符参数名集合必须是基准占位符参数名集合的子集（禁止引入未知额外占位符）；
    - 凡触发上述任一违规的消息，将整条消息中的所有 `{` 替换为 `&#123;`、所有 `}` 替换为 `&#125;`（每条违规消息计入 `blocked_icu += 1`）。
- **翻译文案抗 XSS 净化（`blocked_xss`）**：
  - 对每条翻译字符串执行净化：
    - 剥离 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`；
    - 整块剥离危险容器及其内部文本（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`）；
    - 剥离包含 `on*` 事件属性、危险 URI 协议（对 `href`/`src`/`action`/`xlink:href`/`formaction` 进行多轮 HTML 实体解码与去除空白控制字符后匹配 `javascript:`、`vbscript:`、`data:`、`file:`、`//`）或危险内联样式（`style` 属性经实体解码与去空白/注释后包含 `expression(`、`url(javascript:`、`-moz-binding`）的 HTML 标签；
    - 每拦截一处注释、危险容器或恶意标签计入 `blocked_xss`。
- **回退链环路与缺失翻译键审计（`fallback_cycles` / `missing_keys`）**：
  - 基于 `fallbacks` 映射构造有向图，提取全部去重简单有向环，规范旋转为字典序最小语言标识开头并闭合收尾，按字典序升序输出到 `fallback_cycles`。
  - 以清洗后 `baseLocale` 的全部翻译键集合为基准，检查其他每个保留语言包缺失的键：若某语言存在缺失键，则写入 `missing_keys[loc] = [字典序升序缺失键]`（无缺失则不包含该语言键；`missing_keys` 键按字典序输出）。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/i18n-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.json`/`.map` 文件，输出 JSON：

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

`i18n-manifest.json` 结构包含：
- `runtimeEntry`: `{ "file": "assets/runtime.js", "integrity": "..." }`
- `baseLocale`: `"en"`
- `catalogs`: `{ "<loc>": { "file": "assets/locales/en.json", "expectedKeys": ["k1", ...], "integrity": "..." } }`
- `chunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.json` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `runtimeEntry.file`、`catalogs[*].file`、`chunks[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `runtimeEntry.file`（`entry: "runtimeEntry"`）、`catalogs[loc].file`（`entry: "catalog:" + loc`）、`chunks[k].file`（`entry: k`）物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `chunks[k].imports[]` 中某键不在 `chunks` 中时，记 `{"entry": k, "ref": depKey, "reason": "missing_key"}`；
  - 对每个物理存在且可解析为 JSON 对象的 `catalogs[loc].file`，检查其 `expectedKeys[]`（若为数组）：凡在字典 JSON 中缺失的键记 `{"entry": "catalog:" + loc, "ref": key, "reason": "missing_translation"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `runtimeEntry`、所有 `catalogs[loc]`（`entry: "catalog:" + loc`）与所有 `chunks[k]`：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `runtimeEntry`、所有 `catalogs[loc]` 及 `isCritical === true` 的 `chunks[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：基于 `chunks` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node i18nshield.mjs bench` 执行大规模多语言翻译包净化与国际化发布目录审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
