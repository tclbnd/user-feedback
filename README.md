# searchshield · 企业站内检索配置与发布审计

使用 Node.js 20 或以上版本，无第三方依赖。`node searchshield.mjs clean examples/search.json` 净化配置，`node searchshield.mjs audit examples/release` 检查发布物。`node --test tests/test_basic.mjs` 执行基础检查。`node searchshield.mjs bench` 输出标准负载耗时与进程峰值驻留内存。

## 检索配置

`clean(input)` 接收 JSON 对象。输出包括 `suggest`、`pins`、`highlight`、`aliases`、`synonyms`、`wildcards`、`cycles` 和 `errors`。未提供的联想入口为 null，未提供的集合为空。联想入口或置顶地址只能是具有公开目标的绝对 HTTPS 地址，或从一个斜杠开始的站内路径。保留合规地址的原文，包括查询和片段。拒绝协议相对地址、原始或编码的路径越级和反斜线、控制字符、用户信息以及非公开字面地址。采用离线规则辨别地址，对单标签主机、本地专用后缀、内网、环回、保留、文档及其它专用地址段拒绝。公开的映射 IPv4 地址按其 IPv4 分类。此接口验证登记值的文本形式。

置顶条目含 `title`、`url` 和 `highlight`，标题是纯文字字段，非法地址的卡片从输出移除。置顶卡片的 `highlight` 与配置顶层的 `highlight` 提供净化后的片段。只保留小写、无属性、成对的 `mark`、`b`、`em`，所有属性都丢弃。注释，包括非标准结尾，和被禁的容器及其内容均丢弃。普通未知标签去掉标记、保留正文。缺失闭合的属性或容器按剩余内容不可见处理。实体形式的文字仍作为文字保留。对于结束标签，只关闭当前成对的高亮，遗漏的结束标签在片段尾补齐。被禁容器为 script、style、iframe、object、template、svg、math、noscript、textarea、title、xmp、noembed、noframes、plaintext。

`aliases` 将词映射到一个词，`synonyms` 将词映射到有序去重的词列表。两个集合共同构成有向图，未定义的目标视为叶子。输出所有简单有向循环，重复边只计一次。每个循环从字典序最小的节点开始，同时在结尾重复该节点。循环成员从两张映射表删除，循环报告按节点序列字典序输出。保留键 `__proto__`、`constructor`、`prototype` 在任一层记录为错误，其键值不进入输出，映射也拒绝把它们当作目标。

通配词最长九十六个 UTF-16 单元，只允许字母、数字、空格、下划线、点、短横线、星号和问号。星号最多两个且不能相邻，问号最多八个。报告 `errors` 由 `{path, reason}` 构成，按 JSON Pointer 路径排序，原因包括 `unsafe-url`、`unsafe-wildcard`、`reserved-key`、`invalid-term`。

## 发布清单与输出

`audit(root)` 读取 `release.json`，从 `dist/` 递归清点普通文件。映射的键和值示例见 `examples/release`。清单 `modules` 中每个模块声明 `entry`、`dictionary`、可选的 `chunks`、`critical` 和 `deps`。两种分片字段均为相对文件名列表，`critical` 表示要求强摘要的分片。文件路径以斜杠分隔，不允许空段、点段或上级段。符号链接不作为发布资产。以下字段均为列表。

- `orphans` 列出全部未被任何模块引用的资产，相对于发布内容目录，排除 `.map`。
- `missing` 使用 `{module, kind, file}` 逐角色列出未声明或缺失的文件。未声明时 file 为 null。
- `missingDeps` 使用 `{module, dependency}` 列出未定义的去重依赖。模块有向循环以同义词循环的方式出现在 `cycles`。
- `integrity` 使用 `{file, status}` 报出所有摘要异常。入口与关键分片必须声明摘要。清单顶层 `integrity` 将文件名映射到 `sha256-`、`sha384-` 或 `sha512-` 加标准 Base64。无声明为 `missing`，算法无效为 `invalid`，对应文件缺失为 `missing-file`。存在的文件带支持的前缀时，摘要值任何不一致均为 `mismatch`。
- `tokens` 使用 `{file, line, column, original}` 报告脚本及样式中出现的合成令牌。只识别 `SEARCH_DEMO_` 加十二个大写英文字母或数字的示例标识，报告只含坐标。生成行列从一开始，按 UTF-16 单元计算列，按文件、行列排序。
- `original` 为 `{file, line, column}` 或 null。采用对应生成行上目标列的左邻或等位段。无原址段覆盖其后的区间。支持本地外链查询串、JSON Base64 或百分号编码内联、嵌入分段及本地分段链接，支持跨行持续的源索引、源行、源列、名称差值及负增量。分段偏移的列值只用于其首行。原文件结合 `sourceRoot` 和映射所在目录解析，普通文件用相对发布根目录的路径表达。各资产最后一个映射指令生效。无映射、无覆盖或无法解析时原址为 null，无法解析的资产同时出现在 `mapErrors`。

标准基准包括三千二百份配置和一百八十个带映射的模块。计时含配置净化和完整资产审计，准备样本在计时外。目标耗时不超过 0.45 秒，峰值 RSS 不超过 180 MiB。

规范参考：[ECMA-426](https://tc39.es/ecma426/2024/)、[IANA IPv4 专用地址](https://www.iana.org/assignments/iana-ipv4-special-registry)、[IANA IPv6 专用地址](https://www.iana.org/assignments/iana-ipv6-special-registry)。
