# gqlshield

GraphQL 查询文档抗片段环/深度/别名/批量放大净化及前端 Federation 子图构建清单（`federation-manifest.json` + SRI + SourceMap）审计工具。

## 命令入口

```bash
node gqlshield.mjs clean <input.json>
node gqlshield.mjs audit <dist_dir>
node gqlshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <input.json>`

输入 JSON 对象格式：

```json
{
  "query": "query { ... }",
  "batch": ["query { ... }"],
  "maxDepth": 5,
  "maxAliases": 8,
  "maxBatch": 4,
  "allowIntrospection": false
}
```

若提供 `batch`（数组）则按批量查询处理，否则将单个 `query` 视作单元素数组；默认 `maxDepth = 5`、`maxAliases = 8`、`maxBatch = 4`、`allowIntrospection = false`。

输出 JSON：

```json
{
  "ok": true,
  "queries": ["..."],
  "max_observed_depth": 0,
  "alias_count": 0,
  "fragment_cycles": [],
  "blocked_cycles": 0,
  "blocked_abuse": 0
}
```

净化规则：
- **注释与字符串词法**：剥离注释 `#...` 直至行尾，但严禁截断双引号字符串 `"..."`（含 `\"` 转义）及三引号块字符串 `"""..."""` 内部出现的 `#` 字符。
- **批量上限**：若 `batch.length > maxBatch`，丢弃超出 `maxBatch` 的查询条目，每丢弃一条计入 `blocked_abuse`。
- **内省防护**：当 `allowIntrospection === false` 时，任何以 `__schema` 或 `__type` 为目标字段名的选择项（无论是否使用别名如 `x: __schema`、无论位于顶层操作还是内联/具名片段内）一律整棵子树丢弃并计入 `blocked_abuse`；合法的 `__typename` 予以保留。
- **指令白名单与防堆叠**：仅放行 `@include` 与 `@skip` 指令；未知或危险指令（如 `@defer`、`@stream`、`@deprecated`、`@live` 等）剥离并计入 `blocked_abuse`；同一字段上重复出现同一指令名（如 `@skip(if:false) @skip(if:false)`）仅保留首个，其余剥离并计入 `blocked_abuse`。
- **片段循环检测（`fragment_cycles` / `blocked_cycles`）**：基于文档中所有 `fragment Name on Type { ... }` 之间的 `...Target` 展开关系构造有向图，提取全部去重简单有向环，每个环规范旋转为字典序最小片段名开头并闭合收尾（如 `["A", "B", "A"]`），整体按字典序升序输出到 `fragment_cycles`；展开或净化时遇环回引用须断开并丢弃该回边，每断开一次环引用计入 `blocked_cycles`。
- **展开后有效深度（`maxDepth`）**：计算每个操作在展开具名片段与内联片段后的实际字段嵌套深度（顶层操作下的直接字段深度为 `1`，其子选择集内字段深度为 `2`，依次递增；片段本身不增加深度，但片段内字段从引用点深度继续累加）。凡超过 `maxDepth` 的字段子树一律剪枝丢弃并计入 `blocked_abuse`；`max_observed_depth` 为净化保留后全部查询的最大有效字段深度。
- **展开后别名放大（`maxAliases`）**：按单个查询统计所有保留字段中带别名（`alias: field`）的出现总次数（片段被多次展开时每次展开均计入该查询别名计数）；累计超过 `maxAliases` 后，该查询中后续所有带别名字段一律剪枝丢弃并计入 `blocked_abuse`。`alias_count` 为全部保留查询的合法别名总数。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/federation-manifest.json`、`assets/` 目录及全部 `.js`/`.mjs`/`.graphql`/`.gql`/`.map` 文件，输出 JSON：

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

`federation-manifest.json` 结构包含：
- `gatewayEntry`: `{ "file": "assets/...", "integrity": "..." }`
- `subgraphs`: `{ "<name>": { "bundle": "assets/...", "schema": "assets/...", "imports": [...], "integrity": "..." } }`
- `sharedChunks`: `{ "<chunkKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下所有 `.js`/`.mjs`/`.graphql`/`.gql` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `gatewayEntry.file`、`subgraphs[*].bundle`、`subgraphs[*].schema`、`sharedChunks[*].file` 引用的，按字典序升序输出；
- **`broken_refs`**：
  - `gatewayEntry.file`（`entry: "gatewayEntry"`）、`subgraphs[s].bundle`、`subgraphs[s].schema`、`sharedChunks[k].file` 指向文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `subgraphs[s].imports[]` 或 `sharedChunks[k].imports[]` 中某键既不在 `subgraphs` 也不在 `sharedChunks` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 读取每个存在的 `subgraphs[s].schema` 文件，若注释行含 `# @requires-subgraph: <target>` 且 `<target>` 不在 `subgraphs` 中，记 `{"entry": s, "ref": target, "reason": "missing_subgraph"}`；
  - 去重后按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `gatewayEntry`、所有 `subgraphs[s]`（检查 `bundle`）和所有 `sharedChunks[k]`（检查 `file`）：若声明合法格式 `integrity`（`(sha256|sha384|sha512)-<base64>`）且物理文件存在，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `gatewayEntry`、全部 `subgraphs[s]` 及 `isCritical === true` 的 `sharedChunks[k]`：必须提供合法的 `sha384-` 或 `sha512-` 摘要，若缺失、格式非法或仅用 `sha256-`，记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `subgraphs` 与 `sharedChunks` 的 `imports` 构造有向图，提取全部去重简单有向环，每个环规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持外链 `.map` 剥离 `?query`/`#hash` 及内联 `data:application/json(;charset=...)?;base64,...`），支持标准 v3、分段 Index Map（`sections` 含 `offset`）与 `sourceRoot` 拼接，完整 Base64-VLQ（含负数增量）定位 `aws_key`（`AKIA[0-9A-Z]{16}`）、`github_token`（`ghp_[A-Za-z0-9]{20,}`）、`stripe_key`（`sk_live_[A-Za-z0-9]{16,}`）、`private_key`（`-----BEGIN [A-Z ]*PRIVATE KEY-----`），输出 `{"gen_file", "kind", "gen_line", "gen_col", "orig_source", "orig_line"}`（均为 1-based；同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node gqlshield.mjs bench` 执行大规模查询净化与联邦子图清单综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
