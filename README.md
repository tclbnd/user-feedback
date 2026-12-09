# widgetshield

第三方客服、公告及评分挂件的离线发布检查器。使用 Node.js，无第三方依赖。地址仅用于配置判定，发布文件与映射仅作为文本或原始字节读取。

```sh
node widgetshield.mjs clean examples/merchant.json
node widgetshield.mjs audit examples/release
node widgetshield.mjs bench
node --test tests/test_basic.mjs
```

成功时输出一个 JSON 对象。发现配置违规或分发问题也返回零。文件读取错误、无效 JSON 与用法错误返回非零退出码。

## 挂件配置

根对象的 `widgets` 为挂件数组。每条包括 `id`、`hosts`、`sandbox`、`telemetry` 与可选的 `view`。挂件标识以小写字母开头，后接小写字母、数字或连字符，最多四十位。首个合法标识有效。递归移除整个输入中大小写不敏感的 `__proto__`、`constructor` 和 `prototype` 键，每次移除计一次。

- `hosts` 只接受完整的公共 HTTPS 来源，允许末尾的单斜杠和显式端口，拒绝路径、查询串、片段、通配、用户信息、私有网段、回环、链路本地、云元数据及映射 IPv6 地址。仅按字面量与 URL 解析结果判断。结果使用规范来源，默认端口消去，重复来源保留首次出现。
- `sandbox` 按输入顺序去重。允许 `allow-scripts`、`allow-same-origin`、`allow-forms`、`allow-popups`、`allow-modals`、`allow-top-navigation-by-user-activation`。若申请执行脚本，则移除同源放行项，无论两者顺序如何。拒绝未经手势的顶层跳转、弹窗脱离沙箱和其它放宽项。
- `telemetry` 的条目为 `{event, url, host?}`。事件为 `impression`、`engagement` 或 `error`。地址只接受明确公共 HTTPS，允许普通路径及查询串，拒绝片段、用户信息、协议相对形式、内网和逐层解码后的路径穿越或反斜杠。可选的 `host` 必须规范为当前挂件中的已许可来源。一个事件与一个来源组合保留第一条合法记录，缺省来源的事件属于独立组合。地址保持原写法，来源写为规范值。
- `view` 包含 `welcome`、`content` 和 `style`。净化后的片段保留普通文字、段落、标题、列表、强调、安全链接和图片，剔除危险容器及其内容、注释（包括非标准结束符）、事件和其它不许可属性。允许标题和图片替代文字。多重字符引用处理后，链接仍须为公共 HTTPS 地址、普通根路径或页内锚点。图片没有合法地址时删除标签。样式仅接受指定的静态颜色、背景色、字重、字形与对齐，颜色支持常见名称和三位或六位十六进制。规范为 `属性: 值`，以分号加空格分隔。重复属性取最后一个合法值。

## Output

`clean` 返回 `ok`、`widgets`、`removed_keys` 和 `rejected`。每条挂件始终输出三个视图字段，缺字段以空串表示。拒绝原因按输入顺序及来源、沙箱、回传次序列出，形式为 `widget:<挂件下标>:id` 或 `widget:<挂件下标>:host|sandbox|channel:<条目下标>`。下标从零计。

`audit` 读取本地 `widget-catalog.json`，根对象的 `packages` 为目录记录。每包含 `id`、`bootstrap`、`chunks` 数组、`themes` 数组和 `availableThemes` 数组。入口键为 `widget/<包>`，分片与主题键为 `chunk/<包>/<名称>` 及 `theme/<包>/<名称>`。分片和主题记录的名称来自自身的 `id`。每个文件条目使用 `file`、可选的 `integrity` 与可选的 `needs` 数组。依赖可以跨包，入口额外依赖 `availableThemes` 声明的本包主题。入口与 `pinned: true` 的资源必须提供强摘要。

- `orphan_assets` 为 `dist/` 下未分配的普通文件，忽略大小写不敏感的 `.map` 并按路径升序。清单路径必须位于 `dist/`，使用正斜杠，路径段限字母、数字、点、下划线、连字符和 `@`。符号链接被忽略。
- `broken_refs` 的记录含 `{id, ref, reason}`，原因是 `missing_file`、`invalid_path`、`missing_key`、`duplicate_key`。重复键继续使用第一次的登记。按三个字段依次排序并去重。
- `sri_failures` 的记录含 `{id, file, reason}`。具有 SHA-256、SHA-384 或 SHA-512 前缀，只要与文件字节摘要不符就是 `mismatch`。要求强摘要的文件，缺失、不识别或匹配的 SHA-256 记为 `weak_or_missing_sri`。按三个字段依次升序。
- `import_cycles` 输出所有简单有向环。最小键为首，末尾再列起点。去重后按元素逐项升序。
- `secret_findings` 的记录为 `{generated: {file,line,column}, original: {file,line,column}, kind}`。按生成文件、行、列、原始文件、行、列和种类排序。处理分发树里 JavaScript 普通文件的最后一条注解，支持带查询串和片段的本地映射、内联数据和有偏移的索引映射。索引可使用嵌套映射或分发树内的本地分节。原始文件名按映射自身的 `sourceRoot` 拼接。只在映射所载原始正文中检测 `ZQ_WIDGET_FIXTURE_<API|SIGNING>_<12 位大写字母或数字>` 形式的合成凭据。一个标记在同一原始行由不超过它的最近映射列定位。等距时取最早的生成点。报告保留标记原始位置与生成点坐标，字段从一开始，列按 UTF-16 单元计。报告只输出种类与位置。

`bench` 处理二千八百八十条挂载配置、核查一百五十个发布入口并回溯其映射。输出 `ok`、`elapsed_sec`、`retained`、`audited` 和 `findings`。含启动的总耗时最多 0.45 秒，进程驻留内存峰值最多 180 MiB。

源码映射坐标和增量格式见 [ECMA-426](https://tc39.es/ecma426/)。
