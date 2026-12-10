# evguard

面向新能源充电桩运营商互联互通策略的安全净化器与桩企端小程序静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node evguard.mjs clean examples/roaming-policies.json
node evguard.mjs audit examples/evse-mini-dist
node evguard.mjs bench examples/roaming-policies.json examples/evse-mini-dist
node --test tests/test_basic.mjs
```

## 1. 互联互通策略净化与运营商拓扑核查（`clean` / `cleanRoamingPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, headers, keys, policies, types }`：
- **原型链键剥离**：递归删除任意层级的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `roamingPushUrl`（OCPI 漫游异步推送地址）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `tariffTableUrl`、`stationGuideUrl`（费率公示与场站引导地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层百分号编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均保留合规的大小写协议头（如 `HTTPS://`）及合规公网 IPv6，并统一拒绝内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段、八进制/十六进制/单整数十进制 IPv4 变体、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4/NAT64 本地前缀 `64:ff9b:1::/48`/6to4/Teredo 内网封装地址及多层编码路径穿越段。非法字段删除并计入 `removed.addresses`。
- **充电枪接口白名单**（`connectorTypes` 数组）：去首尾空白并转大写，仅允许 `GBT_DC`、`GBT_AC`、`CCS2`、`CHADEMO`、`NACS`，保序去重；非字符串或不在白名单内的条目剔除并计入 `removed.types`。
- **计费策略枚举**（`billingRule`）：去首尾空白并转小写，仅允许 `tou-tier`、`flat-kwh`、`idle-penalty`；非字符串或其余取值删除并计入 `removed.policies`。
- **互联互通自定义请求头**（`ocpiHeaders`）：删除保留键并计入 `removed.keys`；按大小写不敏感检查重名头，重名键全部剔除，同时剔除键或值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **计费说明、安全提示与卡片样式净化**：
  - `tariffNoteHtml`、`safetyTipHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树（如 `script`、`style`、`iframe`、`svg`、`math`、`template`、`form`、`object` 等），仅保留白名单安全标签、安全展示属性（`class`、`lang`、`title`，`img[alt]`）及合规链接/锚点（`a[href]` 允许 `#[\w.-]+` 或安全站点/公网地址，`img[src]` 须通过端点校验），剔除全部 `on*` 事件属性与行内 `style`，并完好保留合法转义文本。
  - `chargerCardCss`：先剥离 `/* ... */` 注释与 CSS 反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 及危险协议值。
- **按运营商拓扑核查**：按 `operatorId` 分组返回字典序排列的：
  - `duplicate_piles`：规范化 `chargers[].evseCode`（去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写），同一运营商下出现超过一次的规范化桩号记 `{ operatorId, evseCode, policies }`，其中 `policies` 按策略 ID 字典序排列；
  - `roaming_cycles`：由 `partnerPeers` 构成的全部有向简单环，旋转至最小字典序节点开头并在末尾闭合 `[a, ..., a]`，记 `{ operatorId, cycle }` 并按字典序排列。

## 2. 桩企端小程序静态包审计（`audit` / `auditEvseMiniDist`）

读取目录根部 `evse-mini-manifest.json`（含 `chunks` 对象），递归遍历子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失文件仅报入 `broken_refs`，不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要，仅认可字节长度与摘要严格匹配的 `sha256`（32B）、`sha384`（48B）、`sha512`（64B）标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的普通文件（排除清单本身及 `.map` 文件），按 POSIX 相对路径字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环（旋转至最小节点开头且闭合尾节点）。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本（`.js`/`.mjs`/`.cjs`）中的 `EVSE_API_[A-Z0-9]{16,}`，依据最后一个有效 `sourceMappingURL` 解析外链或含 `charset` 的内联 base64 SourceMap v3，完整支持多行跨行累计与负偏移 VLQ、分级 `sections`（含外部 `url` 与内联 `map` 及环保护）、`sourceRoot` 路径拼接归并以及坏行隔离，输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

在 4000 条互联互通策略配置与 40 分片小程序发布目录下，端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
