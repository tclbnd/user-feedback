# chartshield

自助 BI 看板发布前的离线净化及静态包审计。仅依赖 Node.js 标准库（Node.js 20 或更新版本）。

```sh
node chartshield.mjs clean examples/dashboard.json
node chartshield.mjs audit examples/build
node chartshield.mjs inspect examples/dashboard.json examples/build
node --test tests/test_basic.mjs
```

三个命令输出一行 JSON。成功退出 0，报告里出现审计问题时仍退出 0。参数、配置根节点或清单格式无效时退出 1 并在标准错误显示诊断。也可导入 `cleanDashboard(config)`、`auditBuild(root)`，返回对应报告。输入不修改，程序不联网，也不改动输入目录。

## 看板配置

`clean` 返回 `{ok:true,dashboard,removed:{keys,urls,templates,styles}}`。按原顺序递归保留无关字段和数组成员。任意对象中的 `__proto__`、`constructor`、`prototype`（区分大小写）整项删除，每个键计一次，被删子树不再计数。

- `drillUrl`、`callbackUrl`、`resourceUrl` 只接受明确的绝对 HTTPS 地址或单斜杠开头的站内路径。禁止协议相对地址、反斜杠、控制字符、用户信息（包括空用户信息）、相对路径中的父目录段及绝对 URL 中的父目录段。百分号或实体反复编码后的等效表示适用同一规则。查询串与片段可保留，不当作路径。拒绝单标签主机、本地/内部/保留域及非公网 IP 字面量。IPv4 映射 IPv6 按所映射的 IPv4 判断。原值合法时按原拼写保留，否则移除字段并增加 `urls`。
- `legendTemplate` 和 `tooltipTemplate` 允许 `p,span,strong,em,b,i,br,ul,ol,li,a,code`。标签名小写。剥离注释、声明、处理指令，以及 `script,style,iframe,object,embed,svg,math,template,form,textarea,video,audio,canvas,applet,frame,frameset,portal,noscript,noembed,noframes,xmp,plaintext` 及其内部内容。自闭合禁用标签及空元素 `embed,frame` 不吞后续正文。普通未知标签只剥外壳。删除孤立闭合标签，补齐允许标签的未闭合部分。文本里的裸小于号输出成文本实体。只保留 `title` 和链接的合法 `href`，属性名小写且双引号输出，先还原实体再转义属性值。安全链接遵守地址约定。重复属性取首次出现。变化的字符串字段各计一次；非字符串模板原样保留。
- `watermarkStyle` 是分号分隔的样式声明。识别 CSS 注释与十六进制转义后，只接受 `color` 的三位或六位十六进制颜色和固定色名（black、white、gray、grey、red、blue、green、navy、teal、transparent），`opacity` 的零到一普通小数，`font-size` 的大于零且至多七十二像素的普通小数，`font-weight` 的 normal、bold 或 100 至 900 整百值，及 `text-align` 的 left、center、right。保留有效声明顺序，名称和值小写，格式为 `名称:值;名称:值`。每个变化的字符串字段计一次；其他类型原样保留。

## 发布目录

根目录的 `chart-package.json` 中，`plugins` 是以唯一插件名为键的对象。插件的 `entry` 是必填文件记录，`chunks` 是渲染引擎分片记录数组，`requires` 是插件名数组，两数组可省略。可选的顶层 `assets` 数组登记共享素材。文件记录为 `{file,sri?}`。路径以构建根为基准，使用非空正斜杠分段，不含点段。审计读取普通文件，忽略符号链接。清单结构正确时，缺失或无效的文件记录写进报告。未知属性不影响审计。

| 输出字段 | 契约 |
| --- | --- |
| `ok` | 报告完成时为 `true`。 |
| `orphan_assets` | `assets/`、`plugins/`、`chunks/` 中递归发现的未登记常规文件，排除扩展名为 `.map` 的文件。 |
| `broken_refs` | `{owner,ref,reason}`。入口、分片分别以 `插件名:entry`、`插件名:chunk` 为 owner，共享素材用 `asset`。缺失、无效文件报 `missing_file`，缺失必填路径的 ref 为空串。依赖用插件名作 owner，未登记依赖报 `missing_plugin`。 |
| `sri_failures` | `{owner,file,reason}`。存在文件的 `sha256-`、`sha384-`、`sha512-` 前缀声明与实际 Base64 摘要不符时报 `mismatch`。入口另须声明格式正确的 SHA-384 或 SHA-512，否则报 `weak_or_missing_sri`。两项可同时出现。缺失文件由 `broken_refs` 报告。 |
| `dependency_cycles` | 所有简单有向插件环。旋转至字典序最小插件名开头并在末尾重复，此过程去重。方向保留，自环表现为两个相同名字。 |
| `credential_locations` | `{generated_file,generated_line,generated_column,source,source_line,source_column}`。只输出文件名及位置，坐标从一开始，列按 UTF-16 单元。 |

数组按字典序排序并去重。问题记录依次按表中字段出现的顺序比较，循环按元素序列比较。

### 示例凭据定位

审计上述三个目录及登记文件中的 JavaScript（`.js`、`.mjs`、`.cjs`）。只扫描合成示例标记 `chart_demo_` 加恰好十六位大写字母或数字，整个标记须有单词边界。位置取生成稿中标记首字符。使用最后一条独占注释行的 `sourceMappingURL`（行注释或块注释），支持包内相对链接（可带查询或片段）、Base64 或百分号编码内联 JSON（可声明 UTF-8）、以及带内嵌子映射或包内子映射链接的 v3 分段映射。映射异常或无法找到候选原稿位置时，保留生成位置，源码三个字段填 null。

每个生成位置使用同一行上不超过该列的最靠后映射点，以该点的原稿坐标为准；一字段无映射段截断前一映射点。分段使用覆盖位置的最近起点，偏移的列只作用在首行。每个普通映射的 `sourceRoot` 与该映射自身的相对 `sources` 项按路径拼接，归并点段。绝对源码名保留，不在前面加根。源码路径用映射记录的逻辑路径，不加发布目录或映射文件所在目录。发现结果不读取任何原稿文件。

## 联合验收

`inspect` 返回 `{configuration,build}`，分别等于 `clean` 和 `audit` 的输出。标准离线负载含 2400 张图表、96 个插件、各插件对应文件与深层素材。运行完整命令的耗时不超过 0.45 秒，进程峰值驻留内存不超过 180 MiB。
