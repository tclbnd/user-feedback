# 通知中心与卡片发布审计

使用 Node.js（无第三方依赖）。从工程目录运行：

```sh
node notifshield.mjs clean examples/feed.json
node notifshield.mjs audit examples/publish examples/release.json
node notifshield.mjs bench
node --test tests/test_basic.mjs
```

## 配置与输出

`clean` 接收任意 JSON 对象，例如含 `channels`、`cards` 及嵌套的 `actions`、徽标和元数据。输出 `{config, blocked:{urls, keys, richText}}`。结构、顺序及无关字段保留。任意深度的 `__proto__`、`constructor`、`prototype` 属性整棵移除，每个被删属性计一次。名为 `href`、`url`、`src`、`icon`、`badgeIcon`、`image`、`deepLink` 的字符串地址字段拒绝时改为 `null`，每个计一次；对象和数组继续按其内容检查。

地址允许带公开主机的绝对 HTTPS URL 或站内以单斜线开头的绝对路径。禁止协议相对地址、反斜线、路径中的点点段（含编码变体）、用户信息、控制字符，以及本机、内网和保留主机与地址。保留主机包括无点名字和以 `.localhost`、`.local`、`.internal`、`.test`、`.invalid`、`.example` 结尾的名字。保留 IP 包括非公网 IPv4 和非全局单播 IPv6；IPv4 映射 IPv6 按其中的 IPv4 判定。仅作静态判断，不查询网络。可接受地址保留其原始字符串。

`title`、`body`、`html` 字符串按富文本规则处理，每个修改后的字段计一次。支持 `p br b strong i em u s ul ol li blockquote code pre span a img`。保留 `a[href,title]`、`img[src,alt,title]` 与其余支持标签的 `title`；丢弃其他属性。控制指令、注释及事件属性删除。对 `script style iframe object embed svg math template noscript video audio` 剥离标签和内容，包含嵌套的禁止块。未知普通标签剥离，保留内容；结束标签只保留与已打开标签匹配的部分。对地址属性按反复解开的实体值检查。输出标签与属性名小写，值以双引号包住并转义，图片和换行按空元素输出。纯文字保留，普通文字里的裸左尖括号转义。

## 发布目录与输出

`audit ROOT MANIFEST` 读取清单 `{entries, templates}`。两者缺省均为空对象。入口和模板示例：

```json
{"entries":{"feed":{"file":"assets/feed.js","integrity":"sha256-…"}},
 "templates":{"welcome":{"assets":["assets/badge.svg"],"uses":["notice"]},
              "notice":{"assets":[],"uses":["welcome"]}}}
```

资产路径相对发布根目录，用斜线分段，不允许空段、点段、点点段、绝对路径或符号链接。模板资产也可使用 `{"file":"路径","integrity":"…"}`；模板摘要可省略，入口必须有合法强摘要。用空白分隔多个摘要。支持标准带填充的 Base64 与 `sha256-`、`sha384-`、`sha512-` 前缀，任何带强前缀但值不匹配的摘要都报 `mismatch`（即使 Base64 格式或长度不对、或同处列出了匹配的另一条摘要）。已有文件对应入口的摘要串既无合法强摘要也无强前缀时，报 `required`；模板提供摘要但无强前缀时也报 `required`。文件缺失时只报告文件缺失。

输出固定包含：
- `missing`：`{owner,file}` 数组，`owner` 为 `entry:名称` 或 `template:名称`。未知模板引用用 `file:"template:被引用名称"` 表示。
- `integrity`：`{owner,file,status}` 数组，每个资产引用最多一条。相同报告合并，先按 `owner` 后按 `file` 排序。
- `orphans`：递归列出的常规文件中未被清单引用的路径，排除 `.map`；按路径排序。
- `cycles`：模板依赖的有向简单环，首项为环中按字典序最小的模板，末项重复首项。按完整数组顺序排序。自环保留。
- `locations`：对目录中全部 `.js` 和 `.mjs` 的每个 `NOTIF_TRACE` 示例标记，列出已定位的 `{file,line,column,source,sourceLine,sourceColumn}`，按生成文件路径及位置排序。行列从一开始，列按 UTF-16 代码单元。以同生成行上不晚于标记位置的最近段为准，未映射位置省略。最近段的原坐标直接输出。支持 Source Map v3 常规和分段映射，外链忽略查询及片段，内联支持 Base64 或百分号编码的 JSON 数据链接及可选字符集参数。本地映射留在发布目录内；分段偏移只在段首行抵消列偏移。来源路径的本地 `sourceRoot` 与 `sources` 按路径合成，保留资产作者声明的相对基准；远程来源根按 URL 合成。映射无效或不可读时省略相应坐标。

排序为字符码单元顺序。命令失败时输出 `{"error":"原因"}` 并以一退出。 `bench` 使用固定批量混合配置和本地资产，输出 `{cards,removedKeys,removedUrls,orphans,mismatches,mapped,elapsedSec}`。整进程墙钟上限 0.45 秒、RSS 上限 180 MiB。

映射格式与坐标术语见 [ECMA-426](https://tc39.es/ecma426/)。
