# tunnelguard

面向城市地下综合管廊巡检机器人准入策略与作业须知的安全净化器，以及管廊端控制台静态发布分包清单与 SourceMap v3 逆向审计工具。运行环境要求 Node.js 20+，无任何第三方依赖，命令行成功时向 `stdout` 输出单行 JSON，参数非法或输入错误时向 `stderr` 输出错误消息并以状态码 `1` 退出。

## 命令行与模块接口

```sh
node --test tests/test_basic.mjs
node tunnelguard.mjs clean examples/gallery-policies.json
node tunnelguard.mjs audit examples/gallery-ops-dist
node tunnelguard.mjs bench examples/gallery-policies.json examples/gallery-ops-dist
```

模块 `tunnelguard.mjs` 具名导出：
- `cleanPatrolPolicies(configObj)`：对应 `clean` 子命令，递归净化巡检机器人准入策略配置并完成管廊分区拓扑核查；输入非普通对象时抛出异常。
- `auditGalleryDist(directory)`：对应 `audit` 子命令，审计管廊端静态发布目录及其分包清单并溯源泄露凭据。
- `benchmark(configPath, directory)`：对应 `bench` 子命令，在单进程内读取配置并连续执行策略净化与发布包审计，返回联合基准耗时与内存指标。

## 1. 巡检机器人准入策略净化与管廊分区拓扑核查（`clean` / `cleanPatrolPolicies`）

输入为包含 `policies` 数组的普通 JSON 对象，递归净化任意嵌套层级并保留其他合规业务字段，返回：

```json
{
  "ok": true,
  "config": { "policies": [] },
  "removed": {
    "endpoints": 0,
    "cabins": 0,
    "modes": 0,
    "headers": 0,
    "keys": 0
  },
  "duplicate_compartments": [],
  "relay_cycles": []
}
```

### 1.1 全层级原型链保留键剥离
- 递归删除任意层级对象（含顶层对象、数组内对象、策略对象、`controlHeaders` 对象与嵌套子对象）中的自有属性 `__proto__`、`constructor`、`prototype`，每删除一项计 `removed.keys += 1`，且不得污染对象原型链。

### 1.2 差异化管廊端点校验
- `robotTelemetryUrl`（巡检机器人遥测回调地址）：**仅允许安全公网 `https://` 地址**，**拒绝一切站内相对路径**。
- `workOrderGuideUrl`（作业指导书地址）、`cabinMapUrl`（管廊舱室平面图地址）：允许**安全站内根相对路径**或**安全公网 `https://` 地址**。
- **安全站内根相对路径**：以单个 `/` 开头（禁止 `//` 开头），不含空白字符、反斜杠 `\`、控制字符（`\p{Cc}`）及零宽/格式字符（`\p{Cf}`）；路径段（`?` 与 `#` 之前）不得含非法 `%` 编码，且经多轮 `decodeURIComponent` 至不动点（超轮次上限或解码失败均拒绝）后不得含 `//`、反斜杠、控制/格式字符及 `.` 或 `..` 路径段；允许查询串 `?` 与片段 `#` 中出现 `..` 或 `%2F..`。
- **安全公网 `https://` 地址**：
  - 允许大小写加密协议（如 `HTTPS://`）及合规公网 IPv6（含 `::ffff:` / `64:ff9b::/96` 映射公网 IPv4）并原样保留；
  - 禁止空白字符、控制/格式字符、反斜杠、非 `https:` 协议、内嵌用户名或密码及 authority 中含 `@`；
  - 禁止通配符 `*`、单标签主机名以及 `localhost` 与内网保留后缀（`.localhost`/`.local`/`.internal`/`.lan`/`.test`/`.invalid`/`.home.arpa`/`.onion`）；
  - IPv4 仅接受标准无前导零四段十进制公网地址，拒绝八进制（如 `0177.0.0.1`、`010.010.010.010`）、十六进制（如 `0x7f.0.0.1`、`0x7f000001`）、两/三段缩略（如 `127.1`）、单整数十进制（如 `2130706433`）及所有私网/保留段（`0.0.0.0/8`、`10.0.0.0/8`、`100.64.0.0/10` CGNAT、`127.0.0.0/8`、`169.254.0.0/16`、`172.16.0.0/12`、`192.0.0.0/24`、`192.0.2.0/24`、`192.168.0.0/16`、`198.18.0.0/15`、`198.51.100.0/24`、`203.0.113.0/24`、`>= 224.0.0.0`）；
  - IPv6 拒绝带 `%` 区域标识、`::`、`::1`、`::/96` 兼容前缀、ULA `fc00::/7`、链路本地 `fe80::/10`、组播 `ff00::/8`、文档段 `2001:db8::/32`、基准段 `2001:2::/48`、`3ff0::/12` 及非 `2000::/3` 段；对 `::ffff:0:0/96`、NAT64 公用前缀 `64:ff9b::/96`、6to4 `2002::/16` 校验嵌入 IPv4 公网合法性，对 NAT64 本地前缀 `64:ff9b:1::/48` 一律拒绝，对 Teredo `2001:0000::/32` 同时校验服务端 IPv4 与按位取反后客户端 IPv4 均为公网地址；
  - 原始路径段与解析后 `pathname`（不含 `?` 与 `#`）均须通过多轮解码路径穿越、反斜杠与控制/格式字符校验。
- 校验失败或非字符串时删除该字段并计 `removed.endpoints += 1`。

### 1.3 舱室管线类别与机器人准入模式白名单
- `cabinTypes`（数组）：非数组则删除该字段并计 `removed.cabins += 1`。数组每项去首尾空白转大写，白名单限定为 5 类地下综合管廊舱室编码：
  - `POWER_CABLE`、`GAS_PIPELINE`、`WATER_MAIN`、`THERMAL_PIPE`、`TELECOM_DUCT`
  - 合法项按首次出现顺序保序去重（重复合法项直接去重不计数）；非字符串或非白名单条目剔除并逐条计 `removed.cabins += 1`。
- `admissionMode`（字符串）：去首尾空白转小写，白名单限定为 3 类机器人准入模式：
  - `rail-autonomous`、`wheeled-escort`、`explosion-proof-manual`
  - 合法则输出规范化小写值；非字符串或非白名单值则删除该字段并计 `removed.modes += 1`。

### 1.4 管廊控制请求头过滤（`controlHeaders`）
- 须为普通对象（否则删除该字段并计 `removed.headers += 1`）。
- 首先剥离内部原型链保留键（`__proto__`/`constructor`/`prototype`）并计入 `removed.keys`（不参与重名统计）。
- 对其余键按小写名统计出现次数：凡大小写冲突（出现次数 > 1）的同名条目全部剔除；同时剔除不符合 HTTP token 语法 `^[A-Za-z0-9!#$%&'*+.^_`|~-]+$` 的键名、非字符串值以及值中含 `\r`/`\n`/`\0` 的条目；上述每剔除一条计 `removed.headers += 1`。

### 1.5 作业须知与气体告警富文本及巡检面板样式净化
- `workNoticeHtml`、`gasAlertHtml`（非字符串删除该字段）：
  - 支持完整 HTML5 实体多轮递归解码至不动点（支持命名实体及十进制/十六进制数字字符引用，非法或代理码点替换为 `\ufffd`）。
  - 剥离注释 `<!--...-->`、CDATA `<![CDATA[...]]>`、声明 `<!...>` 与处理指令 `<?...>`。
  - 整棵子树剥离危险标签（`applet`/`audio`/`base`/`button`/`canvas`/`embed`/`foreignobject`/`form`/`frame`/`frameset`/`iframe`/`input`/`link`/`math`/`meta`/`noembed`/`noframes`/`noscript`/`object`/`option`/`plaintext`/`script`/`select`/`style`/`svg`/`template`/`textarea`/`title`/`video`/`xmp`）；经多层实体编码伪装出的危险标签子树亦须彻底剥离，且原文危险标签内被实体转义的闭合标记不得提前闭合外层原文危险标签。
  - 仅保留安全白名单展示标签（`a`/`b`/`blockquote`/`br`/`caption`/`code`/`dd`/`div`/`dl`/`dt`/`em`/`h1`-`h6`/`hr`/`i`/`img`/`li`/`ol`/`p`/`pre`/`s`/`small`/`span`/`strong`/`sub`/`sup`/`table`/`tbody`/`td`/`th`/`thead`/`tfoot`/`tr`/`u`/`ul`，自动闭合未闭合非空标签）。
  - 剔除所有 `on*` 事件属性、行内 `style` 与含控制字符的属性，同标签重复属性只留首次；仅保留安全展示属性 `alt`/`aria-label`/`class`/`colspan`/`dir`/`height`/`id`/`lang`/`role`/`rowspan`/`scope`/`title`/`width`，以及实体解码后校验通过的 `a[href]`（仅允许 `#[\w.-]+` 安全锚点或允许相对路径的端点校验）与 `img[src]`（须通过允许相对路径的端点校验）。
  - 合法转义文本安全转义输出（文本转义 `&`/`<`/`>`，属性值额外转义 `"` 为 `&quot;`）。
- `patrolPanelCss`（非字符串删除该字段）：
  - 剥离 `/*...*/` 注释（含未闭合尾注），按 CSS 规范解码反斜杠十六进制（1–6 位十六进制及可选单个跟随空白）与反斜杠单字符转义，再清注释并按顶层 `;` 拆分声明（尊重引号、括号与花括号，跳过 `@media { ... }`、`@import` 等 at-rule）。
  - 属性名转小写，仅保留安全外观属性白名单：`align-items`、`background`/`background-color`、`border` 及其四边与 `color`/`radius`/`style`/`width`、`box-shadow`、`box-sizing`、`color`、`display`、`flex*`、`font*`、`gap`、`grid-template-columns`、`height`、`justify-content`、`letter-spacing`、`line-height`、`list-style-type`、`max-/min-height/width`、`margin*`、`opacity`、`overflow*`、`padding*`、`text-align`/`text-decoration`/`text-overflow`/`text-transform`、`vertical-align`、`white-space`、`word-break`。
  - 值仅允许安全字符集，且仅允许安全 CSS 函数 `calc`/`clamp`/`hsl`/`hsla`/`max`/`min`/`repeat`/`rgb`/`rgba`，阻断 `expression()`、`url()`、`image-set()`、`javascript:`、`vbscript:`、`data:`、`behavior`、`-moz-binding` 等；保留项以 `prop: val` 用 `; ` 连接。

### 1.6 按管廊分区归集防火分区重号与应急接驳环路
- 按非空字符串管廊分区编码 `zoneCode` 分组（仅纳入 `id` 为非空字符串的策略）：
  - `duplicate_compartments`：读取策略 `compartments` 数组中每项的字符串 `compartmentNo`，规范化规则为去首尾空白、连续空白（含 Unicode 空白）替换为单个 `-`、折叠连续 `-` 为单个 `-`、转大写（空串忽略）；同分区内同一规范化 `compartmentNo` 被 2 条及以上不同策略持有时（单条策略重复仅计一次），输出 `{ zoneCode, compartmentNo, policies }`（`policies` 升序），整体按 `(zoneCode, compartmentNo)` 字典序升序排列。
  - `relay_cycles`：同分区内以策略 `id` 为节点、`emergencyRelays` 字符串数组为有向出边（仅保留指向同分区已定义策略 `id` 的边，含自环），枚举全部有向简单环；每条环旋转至字典序最小节点起止闭合 `[a, ..., a]`，输出 `{ zoneCode, cycle }`，整体按 `[zoneCode, ...cycle]` 元组字典序升序排列。

## 2. 管廊端分包清单审计与 SourceMap v3 逆向溯源（`audit` / `auditGalleryDist`）

读取发布根目录 `gallery-ops-manifest.json`（含 `chunks` 映射对象，每分片可含 `file`、`integrity`、`assets`、`imports`），返回：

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

- **递归子目录清点与断链/越界/符号链接**（`broken_refs`）：递归扫描发布根目录及其全部嵌套子目录，仅收录普通文件（不跟随符号链接目录或符号链接文件），路径相对发布根采用 POSIX 格式。清单 `file`（当自有键 `file` 存在且不为 `undefined`）或 `assets` 各项若非安全相对路径、含非法字符、逃逸发布根或指向不存在/目录/符号链接，按 `[chunk, path]` 去重记为 `{ chunk, path }` 并字典序升序排列。**关键约束**：当某分片的 `file` 已记入 `broken_refs` 时，**严禁重复记入 `sri_issues`**。
- **多摘要最强受支持强哈希组 SRI 核验**（`sri_issues`）：仅当 `file` 为有效普通文件时核验 `integrity`，异常记 `{ chunk, path, reason }`（`reason` 为 `missing`、`weak_algorithm`、`malformed` 或 `mismatch`，按 `[chunk, path]` 升序）：
  - `integrity` 缺失、`null` 或去空白为空串记 `missing`；非字符串记 `malformed`。
  - 支持空白分隔多条摘要，每条须符合 `^([a-z][a-z\d]*)-(\S+)$`；受支持强算法及强度等级为 `sha512`（64 字节，等级 3）> `sha384`（48 字节，等级 2）> `sha256`（32 字节，等级 1），强摘要值须符合标准 base64（带规范 `=` 填充、解码长度严格等于算法字节数且重编码一致）；语法错误或强算法编码/长度异常记为格式异常，其他算法（如 `md2`/`md5`/`sha1`）记为弱算法。
  - 若存在至少一条合法受支持强哈希，按 W3C SRI 规则**仅选取其中最高强度等级的一组摘要**与文件内容实际哈希比对：该最强组内任一条匹配即合规，全部不匹配记 `mismatch`（较弱强哈希即使匹配亦不放行）。若不存在任何合法受支持强哈希，出现过格式异常记 `malformed`，否则记 `weak_algorithm`。
- **孤儿资产**（`orphan_assets`）：发布目录内未被清单合法 `file` 或 `assets`（以及已解析外链映射文件）引用的普通文件，排除 `gallery-ops-manifest.json` 本身及所有 `.map` 文件（不区分大小写），按字典序升序排列。
- **模块循环依赖**（`module_cycles`）：由各分片 `imports`（仅取指向清单内已定义分片的字符串项）构成的全部有向简单环，旋转至字典序最小节点起止闭合 `[a, ..., a]`，按元组字典序升序排列。
- **管廊凭据 SourceMap v3 逆向溯源**（`credential_locations`）：
  - 扫描清单合法引用的全部脚本文件（`.mjs`/`.cjs`/`.js`，去重按路径升序）中匹配 `/\bTUNNEL_KEY_[A-Z0-9]{16,}\b/g` 的全部泄露凭据。
  - 跳过字符串字面量，仅从代码注释（`//` 行注释与 `/*...*/` 块注释）提取**最后一条有效** `[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*` 指令。
  - 支持外链映射文件（相对脚本目录或站内根路径，防越界与循环引用）与含参数的内联 base64 data URL（`data:application/json(?:;[\w-]+=[\w.-]+)*;base64,<b64>`，含 `charset=utf-8` 等并校验规范 base64）。
  - 完整解析 SourceMap v3：
    - 扁平映射：Base64 VLQ（1/4/5 字段）、多行分号分隔与跨行状态累计、负值 VLQ 偏移、**局部坏行隔离**（单行出现非法 VLQ、生成列倒退或索引越界时回滚本行状态并丢弃本行映射，不影响后续合法行）；
    - 分级索引 `sections`：支持多层嵌套、同一索引内混用内联 `map` 与外链 `url`、校验 `offset: { line, column }` 为非负安全整数且严格递增；**坏段容错与循环保护**（单个 section 若 `map`/`url` 缺失或冲突、外链缺失/越界/循环引用、JSON 损坏或 `version !== 3`，将该坏段隔离为未映射，不影响同索引映射中其他合法 section 的溯源）；
    - `sourceRoot` 逻辑归并：支持绝对 URL、协议相对 `//`、绝对 POSIX 路径 `/...` 以及相对当前映射文件目录规范化拼接；
    - `sourcesContent` 原位核实：按 `\r\n`/`\n`/`\r`/`\u2028`/`\u2029` 折行，列号按 UTF-16 代码单元计数（1-based），同一生成行取生成列 `<=` 凭据起始列的最右侧映射段（无映射或命中 1 字段段时三个源坐标字段为 `null`）；仅当对应 `sourcesContent` 存在且目标 `source_line` 行自 `source_column - 1` 偏移起精确匹配完整凭据串且前后紧邻字符均非 `\w` 时 `confirmed` 为 `true`，否则为 `false`。
  - 输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }`，按 `[file, line, column, source ?? '', source_line ?? -1, source_column ?? -1]` 字典序升序排列。

## 3. 联合性能与内存基准（`bench` / `benchmark`）

单进程内读取策略配置并连续执行 `cleanPatrolPolicies` 与 `auditGalleryDist`，返回：

```json
{
  "ok": true,
  "policies": 4000,
  "removed": { "endpoints": 800, "cabins": 4000, "modes": 1000, "headers": 8000, "keys": 0 },
  "duplicate_compartments": 0,
  "relay_cycles": 0,
  "orphan_assets": 0,
  "broken_refs": 0,
  "sri_issues": 0,
  "module_cycles": 0,
  "credentials": 0,
  "seconds": 0.08,
  "rss_bytes": 55000000
}
```

在 4000 条管廊巡检准入策略与 40 个管廊端分片目录的联合压测下，端到端执行耗时 `seconds <= 0.35`，进程峰值常驻内存 `rss_bytes <= 134217728`（128 MiB）。
