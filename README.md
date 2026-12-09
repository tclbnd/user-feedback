# feedshield

订阅门户接收已经解析为 JSON 的 RSS/Atom 频道配置。本工程离线检查配置与静态阅读器发布目录。需要 Node.js 18 或更新版本，无第三方依赖。

```sh
node feedshield.mjs clean examples/subscriptions.json
node feedshield.mjs audit examples/release
node --test tests/test_basic.mjs
```

`feedshield.mjs` 同时导出同步的 `clean(config)` 和 `audit(root)`，CLI 以相同结构返回单个 JSON 对象。读文件失败或 JSON 非法时退出 1 并返回 `{"ok":false,"error":"..."}`。报告发现问题时仍退出 0，`ok` 表示报告成功生成。

## 频道配置

配置根是对象，`channels` 是以频道名为键的对象。频道的 `subscriptions` 是含 `url` 的订阅项数组，`attachments`（也可置于订阅项内）是含 `url` 的媒体附件数组。地址非法时只删该项的 `url` 字段。配置任意深度的 `feedUrl` 和 `mediaUrl` 同样接受地址校验；任意深度的 `summaryHtml` 和 `cardHtml` 字符串接受摘要净化。其他数据保持原状。任何层级的 `__proto__`、`constructor`、`prototype` 键均删除，包括数组里的对象。

地址必须是绝对 HTTPS URL，原字串不允许空白、控制字符、反斜线、用户信息（包括空用户信息）或可解码为逐级路径的 `..` 段。路径检查覆盖百分号编码、反复编码和编码分隔符，查询与片段单独处理。仅允许有公网形式的主机名或公网字面地址。拒绝单标签主机和本地名称后缀 `.localhost`、`.local`、`.internal`、`.lan`、`.home`，以及内网、回环、链路本地、共享地址、文档示例、多播及保留 IP。IPv4 映射 IPv6 按内嵌的 IPv4 判定。检查不依赖域名解析，夹具中的 `.example` 域名是许可的离线演示域名。合法配置中的地址字符串保留原值。

`aliases` 与 `merges` 是频道内的邻接对象，值是目标字符串或目标字符串数组。合并两类有向边，忽略未声明的边终点和重复边。列举所有简单有向环，包括自环。每个环从按 UTF-16 升序最小的节点起始，尾端重复该节点；相反方向视为不同环。环依频道名与节点序列字典序排列。

摘要允许 `p div span br hr strong b em i u s blockquote pre code ul ol li a img h1 h2 h3 h4`。保留属性 `title alt lang dir class` 和特定标签的 `a[href]`、`img[src]`；其余属性移除。普通标签和属性名统一小写，属性值用双引号并转义引号、尖括号和与号。重复属性只看第一次。链接仅接受同一公网 HTTPS 规则或本页片段。识别经递归实体编码后的地址，安全值用解码后的形式输出。标准数字实体及 `amp colon Tab NewLine quot apos lt gt sol period commat` 可参与地址判断；地址含无法识别的实体也可被拒绝。文本原样保留。删除 `script style iframe object embed svg math template audio video form textarea noscript` 的标记及内容，`embed` 是空元素。删除注释、声明和处理指令，包括以 `--!>` 结尾的注释。其他未知标签剥除标记，保留内容。丢弃未配对闭合标签并闭合保留的普通元素。仅有 `br hr img` 是保留的空元素。

清洗结果为 `{ok, config, blocked: {urls, keys}, rule_cycles}`。计数分别统计被删的地址字段和键，整棵被删键下的内容不另计。净化摘要中的链接不加入配置地址计数。每个规则环表示成 `{channel, cycle}`。

## 发布目录

根目录下有 `feed-release.json`，它包含 `entries`、`channels`、`modules` 三个可省略的对象，键分别是入口、频道和模块名称。

- 入口使用 `{file, integrity, imports}`，频道使用 `{style, index}`，模块使用 `{file, integrity, imports}`。频道资源可省略，但已声明的路径必须可读。入口、模块的 `file` 必填。依赖 `imports` 是模块名数组。
- 文件路径以发布根为基准，使用斜线，不接受绝对路径、盘符、空路径段、点段或符号链接。报告 `{owner, ref, reason}`，其中 `reason` 为 `missing_file`、`invalid_path` 或 `unknown_module`。入口、频道、模块的 `owner` 分别为 `entry:名称`、`channel:名称:style` 或 `channel:名称:index`、`module:名称`。
- 遍历发布目录中的普通文件，未被任一记录引用的为孤儿。清单文件及任何 `.map` 文件免报。符号链接不视为发布文件。
- 摘要字段为单个 `sha256-`、`sha384-` 或 `sha512-` 开头的标准 Base64 摘要，内容与长度必须符合相应算法。已有文件提供了强算法前缀但内容不合法或不符时报告 `mismatch`。入口缺少合法强摘要时另外报告 `weak_or_missing`，包含对应文件缺失时。模块可省略摘要。每条摘要记录是 `{owner, file, reason}`。
- 列举模块的简单有向环，形式与频道规则环相同。
- 扫描发布目录中每个 `.js` 和 `.mjs` 普通文件中的示例凭据标识串，格式是 `feed_preview_` 加 16 个十六进制字符（完整标识符）。凭据检查只报告位置。生成和原始行列都是从 1 起计的 UTF-16 坐标。使用最后一条源码映射指令，外链使用生成文件的相对路径，忽略查询串和片段；内联接受 Base64 JSON 数据地址，包括带字符集声明的形式。普通和分段第三版映射均适用。分段列偏移只施加于该段首行。在同一生成行使用不超过命中列的最后一个片段；无来源片段不回退到更早的片段。来源是 `sourceRoot` 与 `sources` 的路径拼接（相对路径保持相对）；绝对 URL 来源保持其 URL 形式。无映射、映射无效或无对应片段时三个原始字段为 `null`。映射文件只从发布目录读取。
- 输出 `{ok, orphan_assets, broken_refs, integrity_failures, import_cycles, findings}`。发现记录为 `{file, line, column, source, source_line, source_column}`。孤儿按路径排序；缺件按 `owner, ref, reason`，摘要按 `owner, file, reason`，发现按 `file, line, column` 排序，以相同字段去重。

## 批量目标

同一进程对一份含两千四百条订阅、八十个模块、嵌套静态素材和带映射凭据的发布包完成净化与审计。进程用时上限 0.45 秒，峰值驻留内存上限 180 MiB。
