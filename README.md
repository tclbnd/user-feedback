# mapshield

矢量底图上架检查器。需要 Node.js 20 或更新版本。样式净化和地图包审计均可离线执行，无第三方依赖。输入为 JSON，输出为一行 JSON，参数、文件布局或顶层结构不合法时退出一并在标准错误输出带 `error` 的 JSON。下列命令从项目根目录运行。

```sh
node mapshield.mjs clean examples/atlas.json
node mapshield.mjs audit examples/release
node mapshield.mjs inspect examples/atlas.json examples/release
node --test tests/test_style.mjs tests/test_release.mjs
node bench.mjs
```

## Input

`clean <json|->` 读取文件或标准输入的 `{ "styles": [...] }`，保持样式顺序。每个样式是项目采用的矢量样式第八版子集，含字符串 `id`、`version: 8`、来源对象 `sources` 和图层数组 `layers`。来源类型为 `vector`、`raster` 或 `raster-dem`，带 `url` 或非空 `tiles`，同时出现则全部校验。`sprite` 可为一个地址或由唯一非空 `id` 和 `url` 组成的非空数组。`glyphs` 为字形地址。瓦片和字形的花括号模板原样保留。

地址只接受公网 HTTPS 绝对地址或以单斜杠开头的站内路径。地址不得包含用户信息、反斜杠或控制字符，地址路径不得含独立的父级路段或经百分号解码才显现的协议相对地址、父级路段或反斜杠。离线判定公网性，接受结构合法的外部域名及公网单播地址，拒绝单标签主机、典型本地域名后缀和特殊用途地址段，包括 IPv4 映射的 IPv6。DNS 解析和网络访问不属于离线审计。特殊用途地址参照 [IANA IPv4 地址簿](https://www.iana.org/assignments/iana-ipv4-special-registry/) 与 [IANA IPv6 地址簿](https://www.iana.org/assignments/iana-ipv6-special-registry/)。

图层需要唯一非空 `id` 和字符串 `type`。有 `source` 时必须引用自有来源键，只有 `background` 可省略来源。任意层级的对象键或作为来源、图层、雪碧图标识的 `__proto__`、`constructor`、`prototype` 均禁止。图层和数据源出现 `minzoom` 或 `maxzoom` 时须为零到二十四的有限数，最小值不得大于最大值。过滤条件是最多十二级的表达式树，根深度为一。允许运算为 `all any ! == != < <= > >= in !in has !has get geometry-type id zoom literal match case coalesce to-string to-number downcase upcase number string boolean + - * / %`，`literal` 内和 `match` 的候选标签为普通数据。过滤条件中的全局求值和任意调用均不允许。

净化样式及来源的 `attribution` 和图层的 `popup`。保留 `a b br code div em i li ol p small span strong ul` 及文本。整段去掉注释，包括非标准闭合的注释，丢弃嵌入容器及其内容。允许属性为 `title`、`style` 和链接的 `href`。链接只保留通过地址检查的值及简单页内锚点。检查考虑数字实体与地址相关命名实体的嵌套写法。行内样式仅可保留十六进制或基本命名颜色、文字粗细和倾斜，以及下划线或删除线等文字装饰。事件、加载资源的声明和其他属性无输出。输入对象和安全字段保持原样，净化只作用于结果副本。

`audit <dir>` 读取目录下的 `map-package.json` 和 `dist/`。清单为 `{ "modules": { "<key>": { ... } } }`。模块必须声明 `entry`，可声明 `style`、`sprite`（不带扩展名的基路径，对应 `.json` 与 `.png`）、`chunks` 关键分片数组、`assets` 其他资产数组、`deps` 模块键数组和 `integrity` 文件名到摘要的映射。路径相对于 `dist`，使用正斜杠，不得有空、当前或父级路段。符号链接不属于资产。所有存在的入口和关键分片必须有 `sha256-`、`sha384-` 或 `sha512-` 加标准 Base64 的完整摘要。其余资产提供摘要时同样核对。

## Output

`clean` 的每项返回 `{ id, accepted, reasons }`，接受时额外返回净化后的 `style`。拒绝原因唯一且按字典序排序，取自 `shape`、`reserved-key`、`tile-url`、`sprite-url`、`glyphs-url`、`layer-source`、`zoom`、`filter`。非法或缺失标识以 `null` 返回。

`audit` 返回 `{ issues, cycles, markers }`。问题项为 `{ code, module, path }`，缺失值用 `null`。按问题类型、模块、路径依次排序去重。`orphan` 为任意深度未被引用的普通资产，排除 `.map`。`missing-entry`、`missing-style`、`missing-sprite`、`missing-chunk`、`missing-asset` 指示缺件，`missing-dependency` 的路径为被引用的模块键。无可用强摘要报 `weak-digest`，强前缀后的值与真实摘要不同报 `mismatch`。清单模块形态不当报 `bad-module`，文件路径不当报 `bad-path`。依赖环按有向简单环枚举，旋转到字典序最小的模块键，重复首键表示闭合，按字典序输出且不合并反向环。

模块脚本中的 `MAP_MARK_...` 是合成发布标记。按资产路径和出现顺序报告 `{ path, token, line, column, original }`。位置使用从零开始的行和 UTF-16 列。源码位置为 `{ source, line, column }`，存在名称时带 `name`。使用生成行内标记之前或重合的最近段，非映射段或找不到时为 `null`。支持第三版平面映射、带额外参数的本地外链、可带字符集的 Base64 内联映射、有偏移的索引段及其本地子映射。源码名称以映射的位置和 `sourceRoot` 为基准解析，包内相对路径不带前导斜杠。审计不会读取被引用的原源码。失效映射为对应脚本报告一个 `bad-map`，仍输出该脚本的生成位置。外链仅允许包内普通文件。映射语义参见 [ECMA-426](https://tc39.es/ecma426/2024/)。

`inspect` 一次返回 `{ styles, release }`，两个字段分别与独立命令的结果相同。标准负载为一千六百套样式与三百二十个模块，每个模块包含入口、样式和两份雪碧图资产，另有六十份映射。离线批量处理至多零点四五秒，进程峰值驻留内存至多一百八十兆二进制字节。
