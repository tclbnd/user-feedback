# 开放平台试调样例与控制台发布巡检

使用 Node.js 20 或以上版本，无第三方依赖。工具仅读取指定的本地资料，不执行样例、不发送请求，也不访问外部地址。

```sh
node apishield.mjs clean examples/console.json
node apishield.mjs audit examples/release examples/manifest.json
node apishield.mjs review examples/console.json examples/release examples/manifest.json
node --test tests/test_basic.mjs
```

模块导出 `clean(config)` 与 `audit(root, manifest)`。组合入口返回 `{clean, audit}`。命令成功时输出一份 JSON，发现巡检问题仍是成功，输入错误退出 1 并返回 `{"error":"…"}`。

## 试调样例

清单包含 `operations` 数组与可选 `meta`。操作的 `id` 是字符串；`endpoint`、`callback` 分别由当前操作的 `origins`、`callbackOrigins` 授权。授权值为仅包含来源的公开 HTTPS 地址。匹配按规范化的主机、协议和端口，授权不能跨操作、跨字段复用。通过的地址保留原字符串，其余返回 `null`。

拒绝协议相对地址、反斜线、空白、控制字符和包含用户信息的地址（包括空的用户信息段）。路径解码前后均不可出现父目录段。主机限公开域名或公网 IP 地址；单标签名称、特殊用途本地域名、私有、共享、测试文档、未指定、回环、链路本地、组播和保留地址以及 IPv4 映射 IPv6 均不接受。此为静态字面规则。

`headers` 是请求头对象，`allowedHeaders` 是该操作允许的头名数组。输出头名统一小写，同名大小写变体全部移除。只保留合法头名及无控制字符的字符串值。无论是否获准，主机、连接、内容长度、预期、转送、保持连接、传输编码、尾部、升级、转发路径，以及 `TE`、`Proxy-*` 和 `X-Forwarded-*` 均禁止。具体标准名为 `Host`、`Connection`、`Content-Length`、`Expect`、`Forwarded`、`Keep-Alive`、`Transfer-Encoding`、`Trailer`、`Upgrade`、`Via`。

`preview` 为响应预览，`errors` 为错误码到说明的字典。净化保留普通文本、段落、强调、列表、引用、代码和安全链接。元素白名单为 `p div span strong b i em code pre blockquote ul ol li dl dt dd br hr a`。仅保留 `title` 与链接元素的 `href`，后一项只接受安全的公开 HTTPS 链接、站内绝对路径、页内锚点。多层实体不能改变目的地的安全分类。注释（包括 `--!>` 结束形态）、处理指令和声明消失。脚本、样式、表单、媒体、嵌入文档和图形等禁用容器连同内容消失；其他非白名单标记消失，普通文字可保留。产物不含孤立闭合标记。

输出为 `{operations, meta}`。每项固定返回 `id, endpoint, callback, headers, preview, errors, meta`，缺省字典为空，非字符串富文本为空字符串。原样保留元数据中可用的键和值，递归删除所有对象层级中的 `__proto__`、`prototype` 和 `constructor`，包括数组内对象及错误码字典。

## 发布巡检

清单放在发布目录之外，含五个可选属性：

| 字段 | 内容 |
| --- | --- |
| `entries` | 入口名到文件相对路径 |
| `locales` | 语言标识到语言分片路径数组 |
| `assets` | 其他已登记路径 |
| `modules` | 模块文件到有向依赖路径数组 |
| `integrity` | 文件到单个完整性摘要 |

文件采用目录内斜线分隔的相对路径，无空段、点段、父目录段或反斜线。符号链接不参与巡检，也不视为可用文件。输出字段如下。

- `orphan` 是分层目录里未获前四项引用的普通文件，排除 `.map`。摘要记录本身不算发布引用。
- `missing` 是 `{kind,owner,file}` 列表。类型为 `entry`、`locale`、`asset`、`module` 或 `dependency`，对应的所属项是入口名、语言、空值、模块名或引用它的模块。去重后按类型、所属项、文件排序。
- `integrity` 是 `{file,reason}` 列表。存在的入口必须申报 `sha256-`、`sha384-` 或 `sha512-` 加相应规范 Base64 摘要。每个存在的已申报文件也须校验。原因是 `missing`（入口未声明）、`invalid`（摘要格式或强度不合规）、`mismatch`（格式正确且字节摘要不符）。缺文件按引用类型处理。
- `cycles` 列出已声明模块的所有简单有向依赖环。每个环从字典序最小模块开始，末尾重复该模块。同一方向的旋转副本合并，反向若存在则独立报告。
- `locations` 查找发布目录中脚本里的合成演示标记，形式为 `APISHIELD_DEMO_` 后接十二位大写字母或数字。每条仅返回 `{file,line,column,original}`，不回显标记。对映射成功的记录，`original` 含 `path,line,column`，未映射时为 `null`。生成位置和原位置均从一开始，列按 UTF-16 单元计。
- `mapErrors` 报告声明的映射缺失或无效的脚本，无映射声明时不报。采用最后一条映射声明。接受带查询串或片段的本地外链、可带 UTF-8 字符集的 Base64 内联映射和分段索引映射。外链及外链分段只能读发布目录中的普通文件。生成行内取不晚于标记的最近映射段，遇到无原位的段不可回退。原位路径按映射文件所在目录与 `sourceRoot` 解析，内联以脚本目录为基准，绝对 URI 保留其来源。

路径和环按字典序输出，标记按文件及生成位置排序。标准规模整次组合巡检的端到端耗时不超过 0.45 秒，进程峰值 RSS 不超过 180 MiB。
