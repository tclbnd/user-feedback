# edgeshield

边缘站点的离线发布检查器。使用 Node.js，无第三方依赖。配置、脚本和映射均作为数据读取。工具不会执行发布脚本、请求地址或解析远程域名。

```sh
node edgeshield.mjs clean examples/alerts.json
node edgeshield.mjs audit examples/release
node edgeshield.mjs bench
node --test tests/test_basic.mjs
```

成功时输出单个 JSON 对象。发现被拒绝的配置或发布缺件仍返回退出码零。文件无法读取、清单不是有效 JSON 或命令无效时返回非零退出码。

## 配置

配置根节点是对象。缺少数组或提供非数组时按空数组处理。检查前递归删除大小写不敏感的 `__proto__`、`constructor`、`prototype` 键。删除一个键计一次，其整个子树随之删除。

| 字段 | 要求 |
| --- | --- |
| `routes` | 按输入顺序处理 `{id, from, to, mode, access}`。标识以小写字母开头，后接小写字母、数字或连字符，总长不超过四十八，避开保留键。标识重复时保留第一条有效规则。模式为 `rewrite` 或 `redirect`，访问等级为 `public`、`authenticated` 或 `private`。 |
| `from`、缓存 `path` | 接受绝对路径和以 `/*` 结尾的非根前缀。普通路径段以字母、数字、下划线或连字符开头，后续可含点号。禁止根通配、嵌入通配、查询串、路径穿越、反斜杠和编码分隔符。前缀匹配按字符比较，所占目录以斜杠结尾。 |
| `to` | 只接受明确的公共 HTTPS 地址，允许查询串。拒绝协议相对地址、凭据、通配主机、回环、内网、链路本地、特殊用途地址、云元数据和映射 IPv6 地址。标准 URL 解析前检查原始路径，拒绝逐层解码后出现的上级目录段、协议相对形式、反斜杠或控制字符。地址判断依据字面量及 URL 的解析结果。 |
| `cache` | 每条形如 `{path, ttl, vary?, query?}`，有效期为一至三千六百的整数。与已声明的认证或私有路由相交即阻止缓存，目标失效的受限路由也保留其路径约束。首段为 `private`、`auth`、`account`、`session`、`admin` 的路径从无缓存资格。可变化字段限接受语言、接受编码、内容协商请求头，按小写保留首次出现。可选的查询键限公开维度 `edition`、`language`、`region` 和 `variant`，统一小写去重并升序，便于生成稳定的缓存键。通配、认证及未知查询维度会使整条规则失效。 |
| `responseHeaders` | 只保留符合 HTTP 字段名语法的字符串值，标签转小写，首个合法同名值优先。拒绝控制字符以及代理改写、转发、主机、消息分帧相关字段。代理改写字段包括 `X-Forwarded-Host`、`X-Original-URL` 和 `X-Rewrite-URL`。 |
| `fallbacks` | 处理 `403`、`502`、`maintenance` 下的 `{markup, style}`。缺失的模板字段按空串处理。 |

回退页保留普通文字和静态段落、标题、列表、引用、强调、链接及图片。移除注释（包括非标准结束符）、危险容器及其内容，清除事件属性和未知属性。保留标题信息和图片替代文字。链接可以是公共 HTTPS 地址、普通根路径或页内锚点，先解析安全判断所需的字符引用。图片没有合法地址时整个标签删除。样式仅保留静态颜色与背景色、字重、字形和文字对齐。颜色支持常见颜色名和三位或六位十六进制写法。声明用 `属性: 值` 格式，分号加空格分隔，同属性保留最后一个合法值。

## Output

`clean` 返回 `ok`、`routes`、`cache`、`responseHeaders`、`fallbacks`、`removed_keys`、`rejected`。拒绝原因按路由、缓存、响应头处理顺序输出，格式为 `route:<下标>:rule`、`route:<下标>:target`、`cache:<下标>:policy` 或 `header:<原名>`。同一路由先判规则，再判目标。下标从零开始。

`audit` 读取 `edge-release.json`。其中 `worker` 是入口记录，键为 `@worker`。中间件放在 `middleware` 对象，按中间件名登记。静态资源放在 `assets` 对象，键为 `asset:<名称>`。每条记录包含 `file`、可选的 `integrity` 和 `imports` 数组。中间件可用 `critical: true` 声明为关键中间件。

- `orphan_assets` 为 `edge/` 下所有未登记的普通文件，排除大小写不敏感的 `.map`。路径按字符升序。清单文件路径必须在该目录且使用正斜杠，路径段限字母、数字、点、下划线、连字符和 `@`。忽略符号链接。
- `broken_refs` 含 `{id, ref, reason}`。非本地合规路径为 `invalid_path`，缺失入口或普通文件为 `missing_file`，依赖键未登记为 `missing_key`，重复注册键为 `duplicate_key`。按三个字段依次排序并去重。
- `sri_failures` 含 `{id, file, reason}`。凡现存文件登记的三种标准摘要前缀后接内容与原始字节摘要不符，一律记为 `mismatch`。入口与关键中间件要求有效的 SHA-384 或 SHA-512。缺失、不识别或匹配的 SHA-256 记为 `weak_or_missing_sri`。按三个字段依次排序。
- `import_cycles` 包含依赖图的简单有向环。每个环从最小键开始，结尾重复起点，去重后按数组元素逐项升序。自环也需报告。
- `secret_findings` 包含 `{generated: {file,line,column}, original: {file,line,column}, kind}`。在已发布的 JavaScript 普通文件中读取最后一个注解，支持本地外链的查询串及片段、带字符集的内联映射、普通映射和索引映射。索引可嵌套或引向发布树内的映射。原始文件名与映射自身的 `sourceRoot` 拼接。只从 `sourcesContent` 识别形如 `ZQ_EDGE_FIXTURE_<API|SIGNING>_<12 位大写字母或数字>` 的合成凭据。对一个原始标记，在同一原始行取不晚于标记的最近原始列对应的生成点，距离相等取最早的生成点。报告原始标记所在列，生成点和原始位置均从一开始，列以 UTF-16 单元计。结果按生成文件、行、列、原始文件、行、列和种类排序。报告只输出种类和位置。

`bench` 批量处理二千八百八十条回源与缓存规则、核查一百六十份发布模块并定位其标记。输出 `ok`、`elapsed_sec`、`retained`、`audited`、`findings`。含启动的总耗时最多 0.45 秒，进程驻留内存峰值最多 180 MiB。

源码映射坐标和增量格式见 [ECMA-426](https://tc39.es/ecma426/)。
