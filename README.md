# 多语言帮助中心发布核对

要求 Node.js 20+，无第三方依赖。命令为 `node helpshield.mjs clean CONFIG` 与
`node helpshield.mjs audit DIRECTORY`。模块也导出同步的 `clean(config)` 和 `audit(directory)`。
成功命令向标准输出写一行 JSON，结构见下。输入无效或无法读取时退出 1，向标准输出写
`{"ok":false,"error":"原因"}`。模块入口在相同条件下抛出异常。审计发现属于正常成功结果。

## 配置

`locales` 按语言标识组织。每个语言可有 `redirects`（起始路径到目标的字典）和
`articles`（文章数组）。文章可带富文本 `body`、`references`（对象数组，链接在 `href`）、
`cards`（对象数组，有 `summary`、`body`、`href` 以及递归的 `cards`）、
`snippets`（对象数组，有 `language` 和字面量 `template`）。其它业务字段原样保留。
整个对象树（包括数组项）移除 `__proto__`、`constructor` 和 `prototype`。计数覆盖被删字段内的同类键。

地址在去除首尾空白和展开实体后，只接受公开 HTTPS 地址或单斜杠起始的站内地址。
拒绝协议相对、任意用户信息标记、反斜杠、控制字符、内网、环回、保留地址和本地名称。
主机判断仅依赖字面量及地址语法，不访问网络。IPv4 映射的 IPv6 地址遵循对应的 IPv4 规则。
拒绝路径部分的上级目录段及编码变形，包括多轮百分号编码和编码后的路径分隔符。
查询和片段里的双点不是路径穿越。坏链接移除字段，坏重定向移除整条。
每条被删除的重定向计一次。重定向起点须为站内路径；站内目标的查询和片段不参与环判断。
环节点使用规范路径（点段、非保留字符的百分号形式和末尾斜杠等价）。不同语言的规则组成同一张图。

富文本和卡片字段都是 HTML 片段。保留常见结构和排版、表格、链接、图片与折叠标签；
剥离注释（含 `--!>`）、声明及处理指令。`script style iframe xmp noscript textarea title noembed noframes
object svg math template form video audio` 连同子内容剥离，孤立的结束标签也丢弃。
未知标签只剥除标签本身。允许标签和属性名转为小写，属性使用双引号，重复属性只考虑第一次。
保留通用的 `title lang dir class id aria-label`，及链接 `href`、图片 `src alt width height`、
表格单元格的跨度与表头作用域、有序列表的 `start`、折叠的 `open`。地址属性采用同样的地址规则，
无效地址移除并计数。富文本中的文本实体保留；属性实体展开后按属性值转义。
代码模板整体是纯文本，转义与号和尖括号并保留空白。语言名只接受字母开头、最多二十四个字符的
字母、数字、加号和连字符标识。未知语言名字段移除，模板仍保留。

净化结果为 `{ok:true, config, blocked:{urls,keys}, redirect_cycles}`。每个环重复首节点以表示闭合，
按最小节点旋转，去重后按逐节点的字典序排列。环是报告项，清理后的有效规则保留供编辑者处理。

## 发布目录

入口清单固定为 `help-release.json`。路径为目录内以斜杠分隔的规范相对路径，不访问符号链接。
清单字段如下，缺省字段视为空集合。

| 字段 | 格式 |
| --- | --- |
| `entrances` | 语言到入口路径 |
| `search`、`locales` | 语言到对应的检索或多语言分片路径数组 |
| `assets` | 独立发布资源路径数组 |
| `modules` | 站内模块路径到依赖路径数组 |
| `integrity` | 路径到空白分隔的完整性摘要 |

审计输出 `{ok:true,missing,orphans,integrity,module_cycles,credentials}`。

- `missing` 元素为 `{kind,owner,path}`，类别为 `entrance`、`search`、`locales`、
  `asset`、`module` 或 `dependency`。所有者为对应语言或依赖发起路径，无所有者时为空字符串。
  去重后按类别、所有者、路径排序。
- `orphans` 为目录递归扫描得到的孤儿路径，入口、分片、独立资源和从这些根可达的依赖算作已使用。
  清单自身和后缀为 `.map` 的文件不计为孤儿。
- `integrity` 元素为 `{path,status}`，按路径排序。已签名文件不存在为 `missing`。
  入口存在但没有强摘要为 `required`，非入口已声明但不含强摘要为 `invalid`。
  强摘要为 `sha256-`、`sha384-` 或 `sha512-` 加标准带填充的 Base64。文件存在且任一
  强摘要载荷与实际摘要不符时报告一次 `mismatch`。正确摘要不产生报告。
- `module_cycles` 用与重定向环相同的顺序报告所有清单模块环。
- `credentials` 递归检查发布目录内的 JavaScript，包括孤儿模块。只识别演示文本标记
  `HELP_DEMO_TOKEN_` 或 `HELP_DEMO_KEY_` 后接十二至四十八个小写字母或数字。报告
  `{file,line,column,source,source_line,source_column}`，不输出标记本身。按路径、行、列排序。
  生成坐标从标记首字符计，列以 UTF-16 代码单元计。原始坐标取同一生成行上不超过该位置的
  最后一个映射段。`sourceMappingURL` 使用最后一条指令，支持外链相对映射（可带查询或片段）、
  内联 Base64（可带字符集）和分段映射。相对源码路径基于映射文件路径（内联基于生成文件）并
  拼接 `sourceRoot`，绝对源码路径保持绝对。分段的列偏移仅应用该段首行。
  无可用映射时三个源码字段均为 `null`。所有输出坐标从一开始。

路径和环按 UTF-16 字符串字典序排列。

## 资源目标

独立进程从启动到输出的标准大型发布包审计耗时不超过 0.45 秒，峰值驻留内存不超过 180 MiB。
基础用例通过 `node --test tests/test_basic.mjs` 运行。
