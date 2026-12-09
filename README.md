# scadaguard

厂区告警配置和 HMI 发布目录的离线巡检工具。Node.js 20+，无第三方运行依赖。成功时标准输出为一个 JSON 对象。

~~~sh
node scadaguard.mjs clean examples/alarms.json
node scadaguard.mjs audit examples/hmi-dist
node scadaguard.mjs bench examples/alarms.json examples/hmi-dist
node --test tests/test_basic.mjs
~~~

## 告警配置

输入为含 `alarmRules` 数组的 JSON 对象。`clean` 返回 `alarmConfig`、`removed`、`duplicate_tag_codes`、`escalation_cycles`。无关数据和数组顺序保持原样。净化适用于配置树中各层的同名字段。

| 字段 | 保留条件和计数 |
|---|---|
| `dispatchWebhookUrl` | 仅公网 HTTPS。 |
| `runbookUrl`、`panelLinkUrl` | 公网 HTTPS，或单个 `/` 起始的安全站内路径。每个删掉的地址字段计入 `removed.endpoints`。 |
| `allowedSeverities` | 首尾去空白、转大写，合法值为 `INFO`、`WARN`、`MAJOR`、`CRITICAL`。合法重复项保留第一次且不计入剔除。每个非法项计入 `removed.severities`，非数组折为 `[]` 并计一次。 |
| `authAlg` | 首尾去空白、转小写，仅保留 `ed25519`、`es256`、`hmac-sha512`。每个非法值计入 `removed.policies`。 |
| `plcHeaders` | 保留原拼写的 HTTP token 头名和字符串值。大小写重名的所有条目、非法键名、非字符串值及键或值含 CR/LF/NUL 的条目逐项计入 `removed.headers`，每项只计一次。非对象折为 `{}` 并计一次。 |

对象中 `__proto__`、`constructor`、`prototype` 各计入 `removed.keys` 后丢弃整个属性。PLC 头名的保留字判断不区分大小写。已因整个属性移除而不可达的值不重复计数。

公网地址校验按地址字面值离线运行。拒绝用户凭据、单标签及本地后缀主机、非标准 IPv4 写法、非公网及保留网段。检查 IPv4-mapped IPv6、NAT64、6to4、Teredo 中携带的 IPv4，Teredo 的服务端与客户端都须符合公网条件。IPv6 未指定、回环、ULA、链路本地及保留地址拒绝。路径中的控制字符、格式控制字符、反斜杠、双斜杠和穿越段在原始及逐层百分号解码后均拒绝。点段带分号参数也视作穿越。查询串和片段独立于路径检查。

### 工单正文和外观

`ticketBodyHtml`、`sopNoteHtml` 保留安全文本、常用段落/标题/强调/列表/表格/图片和链接元素。安全属性包括 `class`、`dir`、`lang`、`title`，以及 `a[href]`、`img[src|alt|width|height]`、表格单元格的跨度和 `th[scope]`。链接可用 `#[A-Za-z0-9_.-]+` 或站内路径/公网 HTTPS，图片可用站内路径/公网 HTTPS。去掉危险元素的子树、注释、声明、CDATA、事件属性和行内样式，包含多层 HTML 实体及异常大小写写法。未知容器仅保留其中安全的内容。

`alarmCss` 接收外观声明列表。颜色、边框、字体、对齐、尺寸、内外边距和透明度等纯外观声明可以保留。去注释、处理 CSS 转义后，移除规则块、at-rule、绑定及引用资源或执行表达式的值。允许基本色彩函数 `rgb`、`rgba`、`hsl`、`hsla`。输出按原顺序使用 `属性: 值`，以分号加空格拼接。上述两个 HTML 字段和 CSS 字段的非字符串值直接丢弃。

### 厂区拓扑

用非空字符串 `plant` 和 `alarmId` 标识规则。测点编号先去首尾空白，中间空白转连字符、连续连字符压成一个，再转大写。每组不同告警编号共同引用同一非空测点时，输出 `{plant, tagCode, alarmIds}`，按厂区、测点、告警编号字典序排列。`escalatesTo` 可为单个告警编号或编号数组，仅引用本厂区已有编号。相同编号合并升级边，重复边只算一次。每条有向简单环（含自环）输出 `{plant, alarmPath}`。环以最小编号开头并闭合，不反转方向，按厂区和环序列字典序排列。

## 运维面板发布目录

根目录包含 `scada-ui-manifest.json`。其 `modules` 对象以模块 ID 为键，分片字段为 `bundlePath`（根目录相对路径）、`bundleSri`、`loadsModules`（模块 ID 数组）、`panelAssets`（资源路径数组）。模块可省略 `bundlePath` 作为虚拟依赖节点。

- `broken_refs` 记录 `{moduleId, path}`。递归检查实体文件，拒绝绝对路径、反斜杠、越界路径和符号链接。同模块同路径只报一次。缺失文件只进断链结果。
- `sri_issues` 记录 `{moduleId, path, reason}`，只校验存在的主分片。接受 `sha256`、`sha384`、`sha512` 的规范标准 Base64 与正确摘要长度。多摘要以最强的受支持算法为准，同强度至少有一个摘要匹配。理由为 `missing`（空或缺）、`weak_algorithm`（仅有非支持算法）、`malformed`（格式、编码、长度不合格）或 `mismatch`。两组记录按模块 ID 再按路径排序。
- `unlisted_panel_files` 为实体文件路径的字典序列表。排除被清单引用的文件、清单自身和所有 `.map` 文件。
- `module_cycles` 为 `loadsModules` 的全部闭合简单环数组。仅考虑已声明模块，排序和去重同告警环。

### 凭据所在位置

检查被引用的 JS、MJS、CJS 分片。每处匹配 `/\bSCADA_KEY_[A-Z\d]{16,}\b/g` 返回 `{bundle, generatedLine, generatedColumn, sourcePath, originalLine, originalColumn, confirmedInSource}`，按分片路径、生成行列排序。行列从 1 开始，列按 UTF-16 码元计。结果中仅列位置。

使用最后一条有效语法的 `sourceMappingURL` 注释。支持目录内外链、内联 Base64 或百分号编码 JSON，以及 SourceMap v3 的普通映射和多级索引段。外部索引段按当前 map 的位置解析，目录外文件与远程资源均不读取。保留跨行有符号 VLQ 累加，坏行不影响后续有效行。取命中行上不超过生成列的最后一个映射点，只有生成列的段表示未映射。索引段偏移的列只作用于段首行。源路径综合 `sourceRoot`、`sources` 与 map 位置，原文位置必须在 `sourcesContent` 中与凭据逐字匹配才标记已确认。没有映射时，原始路径和行列为 `null`，确认值为 `false`。

## 基准

`bench` 在一个进程运行完整净化与审计，返回 `alarmRuleCount`、`removed`、`duplicateTagGroups`、`escalationLoopCount`、`brokenModuleRefs`、`moduleIntegrityIssues`、`unlistedPanelFiles`、`moduleLoopCount`、`keyFindingCount`、`elapsedSeconds`、`peakRssBytes`。进程外复核从启动计到退出，4000 条规则和 40 个分片的限额是 0.35 秒、128 MiB。
