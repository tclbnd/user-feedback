# oapishield

OpenAPI 3.x 规范文档抗外部 `$ref` SSRF / 循环引用 / 描述 XSS 净化及前端 SDK 发布清单（`sdk-manifest.json` + Operation 对账 + SRI + SourceMap）审计工具。

## 命令入口

```bash
node oapishield.mjs clean <openapi.json>
node oapishield.mjs audit <dist_dir>
node oapishield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <openapi.json>`

输出 JSON：

```json
{
  "ok": true,
  "spec": {},
  "ref_cycles": [],
  "missing_refs": [],
  "blocked_ssrf": 0,
  "blocked_cycles": 0,
  "blocked_xss": 0
}
```

净化规则：
- **外部 `$ref` 与危险 Server SSRF 阻断（计入 `blocked_ssrf`）**：
  - 递归遍历整份文档：凡对象含 `$ref` 字符串字段，仅允许局部 JSON Pointer `^#/[A-Za-z0-9_~./-]+$` 且不得包含 `..` 路径穿越段；任何外部 URI（`http://`、`https://`、`file://`、`ftp://`、`gopher://`、`data:`、`//...`）或相对文件路径引用一律删除该 `$ref` 属性并计入 `blocked_ssrf`；
  - 遍历 `servers` 数组（若存在）：每项 `url` 经去空白后必须以 `https://` 开头，且主机名不得为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]` 或含 `@` 凭据/用户欺骗段；凡违规条目整项移除并计入 `blocked_ssrf`。
- **局部 Schema 循环与悬空引用检测（`ref_cycles` / `blocked_cycles` / `missing_refs`）**：
  - 收集 `components.schemas` 中所有已定义模式名；扫描每个已定义模式子树中所有局部 `#/components/schemas/<Target>` 引用：
    - 若 `<Target>` 不在 `components.schemas` 中，记录到 `missing_refs`（全文档内任意合法局部 `#/components/schemas/<Target>` 指向不存在键时均计入，去重按字典序升序）；
    - 基于已定义模式间引用构造有向图，提取全部去重简单有向环，每个环规范旋转为字典序最小模式名开头并闭合收尾（如 `["Node", "Tree", "Node"]`），按字典序升序输出到 `ref_cycles`，`blocked_cycles` 等于 `ref_cycles.length`。
- **文档描述与链接抗 XSS 净化（计入 `blocked_xss`）**：
  - 递归遍历整份文档内全部 `description` 与 `summary` 字符串字段：
    - 移除所有 HTML 注释（含 `--!>`）与处理指令 `<? ... ?>`；
    - 整块移除危险容器标签及其内部文本（`script`、`style`、`iframe`、`object`、`embed`、`svg`、`math`、`noscript`、`template`、`textarea`、`form`）；
    - 移除非安全 HTML 标签上的 `on*` 事件属性（或直接剥离带事件/非安全标签壳如 `<img>`、`<a>`、`<div>` 等危险注入标签，放行安全纯文本与普通 Markdown 语法）；
    - 拦截 Markdown 链接与图片中的危险协议 `[label](url)` / `![alt](url)` 以及尖括号自动链接 `<url>`：对 `url` 进行多轮 HTML 实体解码与去除空白控制字符后，仅允许 `https://`、`http://`、`mailto:` 或单斜杠相对路径 `/...`（拒绝 `javascript:`、`vbscript:`、`data:`、`file:`、`//...`）；违规链接剥离危险地址保留安全标签文字并计入 `blocked_xss`；
    - 每拦截一处危险容器、注释、事件标签或恶意协议均计入 `blocked_xss`；
  - 遍历 `externalDocs.url` 及 `info.contact.url`：仅允许 `https://`，违规移除该 `url` 字段并计入 `blocked_xss`。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/sdk-manifest.json`、`assets/` 目录及全部 `.js`/`.mjs`/`.d.ts`/`.json`/`.map` 文件，输出 JSON：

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

`sdk-manifest.json` 结构包含：
- `sdkEntry`: `{ "file": "assets/...", "integrity": "..." }`
- `specFile`: `"assets/openapi.json"`（可选）
- `clients`: `{ "<clientId>": { "file": "assets/...", "types": "assets/...", "operations": ["opA", ...], "imports": [...], "integrity": "..." } }`
- `chunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.d.ts`/`.json` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `sdkEntry.file`、`specFile`、`clients[*].file`、`clients[*].types`、`chunks[*].file` 引用的，字典序升序输出；
- **`broken_refs`**：
  - `sdkEntry.file`（`entry: "sdkEntry"`）、`specFile`（`entry: "specFile"`）、`clients[c].file`、`clients[c].types`、`chunks[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `clients[c].imports[]` 或 `chunks[k].imports[]` 中某键既不在 `clients` 也不在 `chunks` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若 `specFile` 存在且可解析为 JSON，收集其 `paths[*][*].operationId` 全集；对每个 `clients[c].operations[]` 中不在该全集里的 `opId`，记 `{"entry": c, "ref": opId, "reason": "missing_operation"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `sdkEntry`、所有 `clients[c]`（检查 `file`）与所有 `chunks[k]`（检查 `file`）：声明合法 `integrity` 且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `sdkEntry`、所有 `clients[c]` 及 `isCritical === true` 的 `chunks[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `clients` 与 `chunks` 的 `imports` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node oapishield.mjs bench` 执行大规模规范文档净化与 SDK 发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
