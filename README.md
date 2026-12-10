# bloodguard

面向血液中心献血浆筛查与用血调拨策略的安全净化器，以及血站端前端静态分包清单与 SourceMap v3 逆向审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/
node bloodguard.mjs clean examples/donor-policies.json
node bloodguard.mjs audit examples/donor-web-dist
node bloodguard.mjs bench examples/donor-policies.json examples/donor-web-dist
# 4000 策略 + 40 分片压测（夹具由 tests/fixtures/bench-dist 提供）
node bloodguard.mjs bench tests/fixtures/bench-dist/policies.json tests/fixtures/bench-dist
```

## 1. 采供血策略净化与血站拓扑核查（`clean` / `cleanPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, components, headers, keys, policies }`：
- **原型链键剥离**：在全部层级递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `dispatchSyncUrl`（用血调拨同步接口）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `donorGuideUrl`、`stationMapUrl`（献血者筛查指引与采血点导航地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均保留大小写协议头（如 `HTTPS://`）与合规公网 IPv6，同时禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、通配符主机、IPv4 私有/回环/链路本地/CGNAT/零网段/基准测试/文档段/保留段及八进制/十六进制/单整数十进制/简写 IPv4 变体、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/多播/`::ffff:` 映射私网 IPv4/NAT64 `64:ff9b::/96` 映射私网 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址以及原始与规范化路径中的多层编码穿越段（查询串与片段中的 `..` 不误伤）。非法字段删除并计入 `removed.addresses`。
- **血液成分白名单**（`bloodComponents` 数组）：仅允许去首尾空白转大写后属于 `WHOLE`、`RBC`、`PLASMA`、`PLATELET`、`CRYO` 五类的字符串，保序去重；非字符串或非白名单条目剔除并计入 `removed.components`。
- **筛查分级策略**（`screenTier`）：去首尾空白转小写，仅允许 `nat-dual`、`elisa-std`、`quarantine-90d`；其余值或非字符串剔除并计入 `removed.policies`。
- **血站自定义请求头**（`centerHeaders`）：删除保留键并计入 `removed.keys`；对其余键按大小写不敏感查重，重名头全部剔除，同时剔除键或值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **采血提示富文本与诊室看板样式**：
  - `donorNoticeHtml`、`deferralNoteHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树（`script`/`style`/`svg`/`iframe`/`math`/`template` 等），保留合法转义文本与安全展示属性（`class`/`lang`/`title` 及 `img[alt]`），`a[href]` 仅留安全锚点 `#[\w.-]+` 或合规端点，`img[src]` 须通过端点校验，剔除所有事件属性与行内 `style`。
  - `clinicBoardCss`：先剥离 `/* ... */` 注释并还原反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按血站维度拓扑核查**：按 `centerCode` 分组返回字典序排列的 `duplicate_bags`（规范化 `bagSerial`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写；跨策略重复记 `{ centerCode, bagSerial, policies }`，其中 `policies` 排序）和 `dispatch_cycles`（同 `centerCode` 下 `transferCenters` 构成的全部有向简单环，最小字典序节点开头且末尾闭合 `[a, ..., a]`，输出 `{ centerCode, cycle }` 按 `[centerCode, ...cycle]` 排序）。

## 2. 血站端静态发布包审计（`audit` / `auditDonorWebDist`）

读取目录根部 `donor-web-manifest.json`（含 `chunks` 对象），递归遍历全部嵌套子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失或越界文件不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要令牌，仅认可字节长度与摘要严格匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部最小字典序旋转有向简单环（含闭合尾节点）。
- **凭据逆向定位**（`credential_locations`）：扫描清单引用的脚本文件，匹配 `BLD_KEY_[A-Z0-9]{16,}`，以最末条有效 `sourceMappingURL` 解析外链或含字符集的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、局部坏行隔离、分级 `sections` 含外部 `url` 与内联 `map`、`sourceRoot` 正确拼接归并及环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并对照 `sourcesContent` 原位核实 `confirmed`。

## 3. 基准目标（`bench`）

4000 条采供血策略配置与 40 个血站端分片目录下，端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
