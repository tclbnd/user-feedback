# satguard

面向商业航天遥感影像分发授权策略的安全净化器与地面站端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node satguard.mjs clean examples/sat-policies.json
node satguard.mjs audit examples/ground-ui-dist
node satguard.mjs bench examples/sat-policies.json examples/ground-ui-dist
```

## 1. 遥感影像分发授权策略净化与星座拓扑核查（`clean` / `cleanSatPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, headers, keys, policies, tiers }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `downlinkNotifyUrl`（星地数传下行通知地址）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `quicklookUrl`、`orbitCatalogUrl`（快视图与轨道编目地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均保留大小写协议头（如 `HTTPS://`）与合规公网 IPv6（如 `[2606:4700::1111]`、映射到公网 IPv4 的 `[::ffff:8.8.4.4]`），并禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/单整数十进制/简写主机、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/多播/文档保留/`::ffff:` 映射非公网 IPv4/NAT64 `64:ff9b::/96` 映射非公网 IPv4/NAT64 本地专用前缀 `64:ff9b:1::/48`/6to4 内嵌非公网 IPv4/Teredo 内嵌非公网 IPv4 与多层编码原始路径穿越段。非法字段删除并计入 `removed.addresses`。
- **影像授权等级白名单**（`licenseTiers` 数组）：仅允许去首尾空白转大写后属于 `OPEN_EDU`、`COMMERCIAL`、`EMERGENCY`、`SOVEREIGN`、`INTERNAL` 的字符串，保序去重；非字符串或不在白名单内的条目剔除并计入 `removed.tiers`。
- **载荷成像模式校验**（`sensorMode`）：去首尾空白转小写，仅允许 `pan-05m`、`multispec-2m`、`sar-xband`；其余取值剔除该字段并计入 `removed.policies`。
- **地面站请求头**（`groundHeaders`）：删除保留键（计入 `removed.keys`）；对其余键按大小写不敏感查重，重名键全部剔除，同时剔除键或值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **载荷元数据富文本与视窗样式**：
  - `metadataNoteHtml`、`usageTermHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树（如 `script`/`style`/`svg`/`iframe`/`template`/`math`/`object`/`form` 等），保留合法转义文本与白名单安全标签及安全展示属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`。
  - `viewerHudCss`：先剥离注释与反斜杠十六进制/字符转义，仅保留白名单安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按星座拓扑核查**：按 `constellationId` 分组返回字典序排列的 `duplicate_scenes`（从每条策略的 `scenes` 中读取 `sceneId`，规范化为去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同星座重复出现记 `{ constellationId, sceneId, policies }`，其中 `policies` 升序排列）和 `relay_cycles`（由 `relayStations` 构成的全部有向简单环，旋转最小节点开头并闭合 `[a, ..., a]` 后按 `{ constellationId, cycle }` 字典序排序）。

## 2. 地面站端静态分包审计（`audit` / `auditGroundDist`）

递归扫描目录全部子目录，读取根部 `ground-ui-manifest.json`（含 `chunks` 对象）：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；文件不存在时不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要声明，仅认可字节长度与标准 base64 摘要匹配的 `sha256`（32B）/`sha384`（48B）/`sha512`（64B）；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map` 文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环（含闭合尾节点、最小字典序旋转）。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `SAT_KEY_[A-Z0-9]{16,}`，以最后一个有效 `sourceMappingURL` 解析外链或带可选 `charset` 参数的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 含外部 `url` 与内联 `map` 及环保护、`sourceRoot` 拼接归并），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 条遥感授权策略配置与 40 个地面站端分片目录下，端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
