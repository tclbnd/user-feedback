# lockguard

面向大型内河水利枢纽船闸通航调度准入策略与过闸通告的安全净化器，以及船闸端控制台分包清单与 SourceMap v3 逆向审计工具。运行环境要求 Node.js 20+，无外部第三方依赖，命令行输出单行 JSON。

```sh
node --test tests/test_basic.mjs
node lockguard.mjs clean examples/lockage-policies.json
node lockguard.mjs audit examples/lock-dist
node lockguard.mjs bench examples/lockage-policies.json examples/lock-dist
```

ESM 具名导出：`cleanLockagePolicies(configObj)`、`auditLockDist(directory)`、`benchmark(configPath, directory)`。

## 1. 船闸通航调度准入策略净化与航段枢纽拓扑核查（`clean` / `cleanLockagePolicies`）

输入为包含 `policies` 数组的 JSON 配置对象，递归净化后保留其他合规业务字段，返回：

```json
{
  "ok": true,
  "config": { "policies": [] },
  "removed": { "endpoints": 0, "vessels": 0, "priorities": 0, "headers": 0, "keys": 0 },
  "duplicate_berths": [],
  "cascade_cycles": []
}
```

- **原型链保留键剥离**：递归删除任意层级对象（含 `lockageHeaders` 内部）中的自有属性 `__proto__`、`constructor`、`prototype`，每删除一项计入 `removed.keys`，且不得污染对象原型链。
- **差异化船闸端点校验**：
  - `lockageCallbackUrl`（船闸通航调度回调端点）：仅允许安全公网 `https://` 地址，拒绝一切站内相对路径。
  - `transitNoticeUrl`（过闸通告详情链接）、`chamberChartUrl`（闸室水位与航道图谱链接）：允许安全站内根相对路径或安全公网 `https://` 地址。
  - 站内根相对路径须以单 `/` 开头（禁止 `//` 开头），不含空白、反斜杠 `\`、控制字符（`\x00-\x1f\x7f`）及零宽/格式字符（`\p{Cf}`）；路径段（`?` 与 `#` 之前）不得含非法 `%` 编码，且经多轮 `decodeURIComponent` 至不动点（超过 48 轮视为异常并拒绝）后不得包含 `//`、反斜杠、控制/格式字符及 `.` 或 `..` 路径段；查询串与片段锚点中的字面 `..` 或编码参数原样保留。
  - 公网 `https://` 地址保留合法大小写协议（如 `HTTPS://`）与合规公网 IPv6 原值，禁止内嵌凭据（`@`/`username`/`password`）、空白、控制/格式字符、反斜杠、通配符 `*`、单标签主机名以及本机与内网保留主机（`localhost` 及 `.localhost`/`.local`/`.internal`/`.lan`/`.test`/`.invalid`/`.home.arpa`/`.onion`）；IPv4 仅接受标准无前导零四段十进制公网地址，拒绝八进制（如 `0177.0.0.1`、`010.010.010.010`）、十六进制、两/三段简写、单整数十进制（如 `2130706433`、`226492679`）及所有非公网/保留段（`0.0.0.0/8`、`10.0.0.0/8`、`100.64.0.0/10`、`127.0.0.0/8`、`169.254.0.0/16`、`172.16.0.0/12`、`192.0.0.0/24`、`192.0.2.0/24`、`192.168.0.0/16`、`198.18.0.0/15`、`198.51.100.0/24`、`203.0.113.0/24`、`224.0.0.0/4` 及以上）；IPv6 拒绝 `%` 区域标识、`::`、`::1`、`::/96`、ULA `fc00::/7`、链路本地 `fe80::/10`、组播 `ff00::/8`、文档段 `2001:db8::/32`、基准段 `2001:2::/48` 及非 `2000::/3` 段，并对 `::ffff:0:0/96`、NAT64 `64:ff9b::/96`、6to4 `2002::/16` 校验嵌入 IPv4 公网合法性，对 Teredo `2001:0000::/32` 同时校验服务端与取反后客户端 IPv4 公网合法性，对 NAT64 本地使用前缀 `64:ff9b:1::/48` 一律拒绝；URL 路径段（不含 `?query` 与 `#hash`）须通过多层编码路径穿越校验。校验失败删除该字段并计入 `removed.endpoints`。
- **过闸船舶类别白名单**（`vesselClasses`）：须为数组（非数组则删除该字段并 `removed.vessels++`）。数组元素去首尾空白转大写，仅允许 `BULK_CARRIER`、`CONTAINER_BARGE`、`HAZMAT_TANKER`、`PASSENGER_FERRY`、`PATROL_RESCUE` 五类编码，按首次出现顺序保序去重（重复合法项不计数）；非字符串或非白名单条目剔除并逐条计入 `removed.vessels`。
- **放行优先级档位白名单**（`releasePriority`）：去首尾空白转小写，仅允许 `standard-queue`、`priority-convoy`、`emergency-express` 三类编码；非字符串或非白名单值删除该字段并计入 `removed.priorities`。
- **船闸调度请求头**（`lockageHeaders`）：须为普通对象（否则删除该字段并 `removed.headers++`）。剥离内部保留键并计入 `removed.keys`（不参与重名判定）；对其余键按小写名查重，大小写冲突（出现次数 > 1）的同名条目全部剔除并逐条计入 `removed.headers`；同时剔除不符合 HTTP token 语法 `^[A-Za-z0-9!#$%&'*+.^_`|~-]+$` 的键名、非字符串值以及值中含 `\r`/`\n`/`\0` 的条目并计入 `removed.headers`。
- **过闸通告与水位警示富文本及闸室信号牌样式净化**：
  - `transitNoticeHtml`、`waterLevelAlertHtml`（非字符串删除该字段）：支持多轮递归 HTML5 实体解码至不动点；剥离注释 `<!--...-->`、CDATA、声明与处理指令，以及危险标签完整子树（`applet`/`audio`/`base`/`button`/`embed`/`form`/`frame`/`frameset`/`iframe`/`input`/`link`/`math`/`meta`/`noembed`/`noframes`/`noscript`/`object`/`option`/`plaintext`/`script`/`select`/`style`/`svg`/`template`/`textarea`/`title`/`video`/`xmp`），经多层实体编码伪装出的危险标签子树亦须彻底剥离，且原文危险标签内被实体转义的闭合标记不得提前闭合外层原文危险标签；仅保留白名单展示标签（`a`/`b`/`blockquote`/`br`/`caption`/`code`/`dd`/`div`/`dl`/`dt`/`em`/`h1`-`h6`/`hr`/`i`/`img`/`li`/`ol`/`p`/`pre`/`s`/`small`/`span`/`strong`/`sub`/`sup`/`table`/`tbody`/`td`/`th`/`thead`/`tfoot`/`tr`/`u`/`ul`，自动闭合未闭合非空标签）与白名单展示属性（`alt`/`aria-label`/`class`/`colspan`/`dir`/`height`/`id`/`lang`/`role`/`rowspan`/`scope`/`title`/`width`，`a[href]` 仅允 `#[\w.-]+` 或安全站内/公网端点，`img[src]` 仅允安全站内/公网端点，剔除 `on*`、行内 `style` 与控制字符属性，同标签重复属性只留首次）；合法转义文本安全转义输出（文本转义 `&`/`<`/`>`，属性值额外转义 `"` 为 `&quot;`）。
  - `chamberSignalCss`（非字符串删除该字段）：剥离 `/*...*/` 注释并按 CSS 规范还原反斜杠十六进制与字符转义，再清注释后拆分声明（跳过 `@... { ... }` 块与 `@import` 等 at-rule）；属性名转小写，仅保留安全外观白名单属性（`align-items`、`background`/`background-color`、`border` 及其四边与 `color`/`radius`/`style`/`width`、`box-shadow`、`box-sizing`、`color`、`display`、`flex*`、`font*`、`gap`、`grid-template-columns`、`height`、`justify-content`、`letter-spacing`、`line-height`、`list-style-type`、`max-/min-height/width`、`margin*`、`opacity`、`overflow*`、`padding*`、`text-align`/`text-decoration`/`text-overflow`/`text-transform`、`vertical-align`、`white-space`、`word-break`）；值仅允许安全字符集，且仅允许安全函数 `calc`/`clamp`/`hsl`/`hsla`/`max`/`min`/`repeat`/`rgb`/`rgba`，阻断 `expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 等，保留项按 `prop: val` 以 `; ` 连接。
- **按航段枢纽拓扑核查**：按非空字符串 `hubCode` 分组（仅纳入 `id` 为非空字符串的策略，跨航段枢纽不合并）：
  - `duplicate_berths`：遍历策略 `berths` 数组中各项的字符串 `berthCode`，规范化规则为去首尾空白、连续空白（含 Unicode 空白）转单个 `-`、折叠连续 `-`、转大写（空串忽略）。同航段枢纽下同一规范化 `berthCode` 被 2 条及以上不同策略持有时（单条策略重复仅计一次），输出 `{ hubCode, berthCode, policies }`（`policies` 升序），整体按 `hubCode`、`berthCode` 升序排列。
  - `cascade_cycles`：同航段枢纽内以策略 `id` 为节点、`cascadeLocks` 字符串数组（指向同航段枢纽梯级联动排档策略）为有向出边（仅保留指向同航段枢纽已定义策略的边，去重平行边，支持自环），枚举全部有向简单环；每条环旋转至字典序最小节点起止闭合 `[a, ..., a]`，输出 `{ hubCode, cycle }`，整体按 `[hubCode, ...cycle]` 元组字典序升序排列。

## 2. 船闸端分包清单审计与 SourceMap v3 逆向溯源（`audit` / `auditLockDist`）

读取发布根目录的 `lock-ops-manifest.json`（含 `chunks` 映射对象，每分片可含 `file`、`integrity`、`assets`、`imports`），返回：

```json
{
  "ok": true,
  "orphan_assets": [],
  "broken_refs": [],
  "sri_issues": [],
  "module_cycles": [],
  "credential_locations": []
}
```

- **递归清点与断链越界**（`broken_refs`）：递归遍历发布目录及其全部子目录，仅收录普通文件（不跟随符号链接目录或符号链接文件），路径相对发布根采用 POSIX 格式。清单 `file` 或 `assets` 为非相对路径、含非法字符、逃逸发布根或目标非普通文件（缺失、目录、符号链接）时记 `{ chunk, path }`（按 `[chunk, path]` 去重升序）。当分片的 `file` 已记入 `broken_refs` 时，不得再重复报入 `sri_issues`。
- **多摘要最强受支持强哈希 SRI 校验**（`sri_issues`）：仅当 `file` 合法且存在时校验 `integrity`，异常记 `{ chunk, path, reason }`（`reason` 为 `missing`、`weak_algorithm`、`malformed` 或 `mismatch`，按 `[chunk, path]` 升序）：
  - `integrity` 缺失、`null` 或去空白为空串记 `missing`；非字符串记 `malformed`。
  - 支持空白分隔多条摘要，每条须满足 `<alg>-<val>`；受支持强算法及强度等级为 `sha512`（64 字节，等级 3）> `sha384`（48 字节，等级 2）> `sha256`（32 字节，等级 1），且摘要值须符合标准 base64（带规范 `=` 填充、解码长度严格等于算法字节数且重编码一致）；不合规语法或强算法编码/字节长度错误记为格式异常，其他算法（如 `md5`/`sha1`）记为弱算法。
  - 若存在至少一条合法受支持强哈希，按 W3C SRI 规则**仅选取其中最强算法等级的一组摘要**与文件内容实际哈希比对：该最强组内任一条匹配即通过，全部不匹配则记 `mismatch`（较弱强哈希即使匹配亦不放行）。若不存在任何合法受支持强哈希，出现过格式异常则记 `malformed`，否则记 `weak_algorithm`。
- **孤儿资产**（`orphan_assets`）：发布目录内未被清单 `file`、`assets` 或已解析外链映射引用、非清单本身且排除 `.map` 文件（不区分大小写）的相对路径，按字典序升序排列。
- **模块循环依赖**（`module_cycles`）：由各分片 `imports` 构成的全部规范化闭合有向简单环（含自环，最小字典序节点起止闭合 `[a, ..., a]`），按元组字典序升序排列。
- **船闸凭据逆向溯源**（`credential_locations`）：扫描全部被清单引用的脚本文件（`.mjs`/`.cjs`/`.js`，去重按路径升序）中匹配 `/\bLOCK_KEY_[A-Z0-9]{16,}\b/g` 的凭据。跳过字符串与模板字面量，仅从代码注释（`//` 与 `/*...*/`）中提取最后一条有效 `[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*` 指令；支持外链映射文件（防越界与循环引用）及含参数的内联 data URL（`data:application/json(?:;[\w-]+=[\w.-]+)*;base64,<b64>`，含 `charset=utf-8` 等并校验规范 base64）；完整支持 SourceMap v3 扁平映射（Base64 VLQ、1/4/5 字段段、跨行累计、负 VLQ 偏移、局部坏行回滚隔离不污染后续行）与分级索引映射 `sections`（支持嵌套、内联 `map` 与外链 `url` 混合、非负递增 `offset: { line, column }` 换算及坏/越界/循环 section 隔离）；`sourceRoot` 逻辑归并支持绝对 URL、URL 型 `sourceRoot`、绝对 POSIX 路径及相对映射文件目录规范化拼接。每处凭据输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }`（按 `\r\n`/`\n`/`\r`/`\u2028`/`\u2029` 折行，列号按 UTF-16 代码单元计数，同一生成行取生成列 `<=` 凭据起始列的最右侧映射段，无映射或命中 1 字段段时三个源坐标字段为 `null`）；仅当 `sourcesContent` 对应源行与源列精确匹配完整凭据且前后紧邻字符均非 `\w` 时 `confirmed` 为 `true`。结果按 `[file, line, column, source ?? '', source_line ?? -1, source_column ?? -1]` 排序。

## 3. 联合性能与内存基准（`bench` / `benchmark`）

单次进程内读取配置并连续执行 `cleanLockagePolicies` 与 `auditLockDist`，返回：

```json
{
  "ok": true,
  "policies": 4000,
  "removed": { "endpoints": 800, "vessels": 4000, "priorities": 1000, "headers": 8000, "keys": 0 },
  "duplicate_berths": 0,
  "cascade_cycles": 0,
  "orphan_assets": 0,
  "broken_refs": 0,
  "sri_issues": 0,
  "module_cycles": 0,
  "credentials": 0,
  "seconds": 0.08,
  "rss_bytes": 55000000
}
```

在 4000 条水利船闸通航调度准入策略与 40 个船闸端分片子目录的联合压测下，端到端执行耗时 `seconds <= 0.35`，进程峰值常驻内存 `rss_bytes <= 134217728`（128 MiB）。
