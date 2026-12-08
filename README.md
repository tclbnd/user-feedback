# maptrace

前端构建产物溯源、发布清单审计与白名单文档规范化的命令行工具（Node.js ESM，零第三方依赖）。

## 命令

- `node --test tests/test_basic.mjs`：基础单元测试
- `node cli.js audit-build <dist_dir>`：扫描目录下的 `.js/.mjs/.cjs/.css` 产物与其映射，输出
  `{"ok":true,"chunks":C,"maps":{"external":E,"inline":I,"indexed":X},"digestsChecked":D,"traces":[...],"issues":[...]}`
- `node cli.js normalize <in.html>`：输出
  `{"ok":true,"html":S,"droppedTags":N,"droppedAttrs":M,"maxDepth":P,"idempotent":true}`
- `node cli.js bench`：生成 400 KiB 级多 Chunk 产物（标准映射、分段索引映射、内联映射）加 201 份文档与 40 KiB 长串负载并审计，输出 `{"ok":true,"seconds":S,"chunkBytes":B,"chunks":C,"traces":T,"issues":U,"docs":K,"outputBytes":O,"maxRssMiB":R}`

## 产物溯源与审计契约

1. 映射来源：`//# sourceMappingURL=` 与 `/*# sourceMappingURL=... */`，取文件中最后一处；`data:...;base64,` 计入 `inline`，其余计入 `external`（URL 编码需解码，`?`/`#` 之后丢弃，按产物所在目录解析）。
2. 映射形态：标准 Source Map v3（`version`/`sourceRoot`/`sources`/`sourcesContent`/`names`/`mappings`）与带 `sections` 的索引映射（计入 `indexed`）。索引映射中第一行的生成列要加上该段 `offset.column`，其余行只加 `offset.line`。
3. `mappings` 解码：生成列在每个 `;` 后归零，源索引、源行、源列、名称索引跨行跨段持续累积，支持负增量回退；允许 4 段元组与 5 段元组混排，允许只有生成列的 1 段元组（视为无源信息）与空行。
4. 标记溯源：对产物正文匹配 `CFG_TOKEN_*`、`INTERNAL_KEY_*`、`PRIVATE_ENDPOINT_*`（后缀取 `[A-Za-z0-9_]+`），每处命中取该生成行上列号不超过命中列且带源信息的最后一个映射段，输出
   `{"chunk":F,"marker":M,"genLine":GL,"genColumn":GC,"originalSource":S,"originalLine":OL,"originalColumn":OC,"originalName":N}`。
   行列号均为 1 基；该行无可用映射段时 `originalSource` 与 `originalName` 为 `null`，`originalLine` 与 `originalColumn` 为 `0`。
   `originalSource` 由 `sourceRoot` 与 `sources[i]` 拼接后规范化（折叠 `.`、`..`、重复 `/`，`scheme://` 前缀保留）；`sources[i]` 为绝对路径或带 scheme 时忽略 `sourceRoot`。
   `traces` 按 `(chunk, genLine, genColumn)` 升序。
5. 清单审计：读取同目录 `manifest.json`（`mode`、`chunks:[{file,integrity}]`、`env-allowlist`）。`issues` 元素为 `{"kind":K,"target":T,"detail":D}`，按 `(kind, target, detail)` 升序，`kind` 取值：
   - `integrity_mismatch`：`sha384-<base64>` 子资源完整性摘要与文件字节不符，`detail` 为实测摘要
   - `integrity_absent`：清单声明的产物没有摘要
   - `chunk_missing`：清单声明的产物不存在
   - `map_pointer_published`：`mode` 为 `production` 的产物仍带外链映射指针
   - `map_missing` / `map_unreadable`：外链映射缺失或无法解析
   - `sources_content_published`：解析到的映射含非空 `sourcesContent`
   - `env_private_key`：`env-allowlist` 中的键不以 `PUBLIC_` 或 `NEXT_PUBLIC_` 开头
   `digestsChecked` 为实际完成摘要比对的产物数。

## 文档规范化契约

1. 保留标签：`p a span ul li code svg path rect circle`；`path rect circle` 输出为 `<tag ... />`。整块丢弃（含子树）：`script style iframe object embed template noscript textarea title xmp form input button select math meta link base`。其余标签只剥外壳、保留内部合法内容。
2. 保留属性：全局 `class title lang dir`、受控 `style`、`a` 的 `href rel target`、`svg` 的 `viewbox width height`、`path` 的 `d fill stroke stroke-width`、`rect` 的 `x y width height rx ry fill stroke`、`circle` 的 `cx cy r fill stroke`；属性名统一小写，`on*` 等其余属性一律丢弃，同名属性只保留首次出现。
3. `href`/`src`：先解码命名实体与十进制、十六进制数字实体（缺分号同样解码）并去掉码位 `<= 0x20` 与 `0x7f` 的字符，仅允许 `https://`、`http://` 与相对路径（不含 scheme、不以 `//` 开头），否则丢弃该属性。
4. `style`：先去 `/*...*/` 注释并解码 `\<hex>` 转义，再按 `;` 拆分，仅保留属性名在 `color background-color font-weight font-style text-align text-decoration margin padding border width height display fill stroke` 内、值匹配 `^[-#A-Za-z0-9 .,%/]+$` 且不含 `url`、`expression`、`javascript`、`vbscript`、`behavior`、`binding`、`import` 的声明，输出形如 `prop: value; prop: value`。
5. 结构恢复：支持无引号属性值与不完整标签；嵌套层数上限 `128`，更深层只展平标签外壳并保留文本与外层节点；标签未闭合时在文末按栈逆序补齐（不做 HTML 隐式闭合，`<li>` 等不会因同级标签出现而提前闭合）；文本转义 `& < >`，属性值转义 `& < > " '`，并满足 `normalize(normalize(x)) === normalize(x)`。

## 指标要求

- 溯源结果与审计结论逐条精确匹配；
- 大体积产物与长文本按输入规模线性处理；
- `node cli.js bench` 总耗时 `<= 0.50s`，峰值驻留内存 `<= 180 MiB`。
