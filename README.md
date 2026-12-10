# fishguard

面向智慧渔港远洋渔船捕捞配额策略配置的安全净化器与渔政端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node fishguard.mjs clean examples/quotas.json
node fishguard.mjs audit examples/fishery-ui-dist
node fishguard.mjs bench examples/quotas.json examples/fishery-ui-dist
node --test tests/test_basic.mjs
```

## 1. 远洋捕捞配额策略净化与渔港拓扑核查（`clean` / `cleanQuotas`）

输入为 JSON 对象（含 `quotas` 数组），递归净化并统计 `removed: { addresses, headers, keys, policies, zones }`：
- **原型链键剥离**：递归删除任意层级对象中的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `vmsReportUrl`（船位监控 VMS 上报端点）：仅允许安全公网 `https://`（保留合法大写协议头如 `HTTPS://` 与合规公网 IPv6）地址，拒绝任何相对路径；
  - `quotaTableUrl`、`portNoticeUrl`（配额公示表与港区海事通告端点）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均禁止内嵌账号凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa` 后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/单整数十进制 IPv4 主机、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/多播/非全局单播/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址及原始与编码路径穿越段；保留合规大写协议头 `HTTPS://` 与合规公网 IPv6。非法端点字段删除并计入 `removed.addresses`。
- **捕捞海域白名单**（`catchZones` 数组）：去首尾空白转大写，仅允许 `COASTAL`、`EEZ_NORTH`、`EEZ_SOUTH`、`HIGH_SEAS`、`PROTECTED`，保序去重；非字符串或不在白名单内的项剔除并计入 `removed.zones`。
- **作业渔具类型策略**（`gearType`）：去首尾空白转小写，仅允许 `longline`、`purse-seine`、`pole-line`；其余非法或非字符串取值删除字段并计入 `removed.policies`。
- **渔港自定义请求头**（`harborHeaders`）：剥离保留键并计入 `removed.keys`；按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **海事通告富文本与码头看板样式**：
  - `maritimeNoticeHtml`、`quotaRuleHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树（如 `script`/`style`/`svg`/`iframe`/`math`/`template`/`object`/`form` 等），仅保留白名单安全标签与安全展示属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 安全锚点 `#[\w.-]+` 或安全端点、`img[src]` 安全端点），剔除事件属性与行内 `style`，并完整保留合法转义文本。
  - `dockBoardCss`：先剥离注释并还原反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按渔港拓扑核查**：按 `harborCode` 分组返回字典序排列的 `duplicate_vessels`（对 `vessels[].vesselRegNo` 去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同港跨配额策略重号记 `{ harborCode, vesselRegNo, quotas }` 且 `quotas` 升序排列）和 `quota_cycles`（由 `transferBoats` 构成的全部有向简单环，含闭合尾节点且旋转至最小字典序节点起止 `[a, ..., a]`，按 `{ harborCode, cycle }` 字典序排列）。

## 2. 渔政端静态分包审计（`audit` / `auditFisheryDist`）

读取目录根部 `fishery-ui-manifest.json`（含 `chunks` 对象）：
- **递归资产与断链越界**（`broken_refs`）：递归扫描全部嵌套子目录，`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；文件缺失或越界时不得重复报入 `sri_issues`。
- **严格多摘要强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`（支持空白分隔多摘要），仅认可标准 base64 编码且解码字节长度与内容摘要均匹配的 `sha256`/`sha384`/`sha512`；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除 `fishery-ui-manifest.json` 及 `.map` 文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环（含闭合尾节点、最小字典序旋转）。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `FISH_KEY_[A-Z0-9]{16,}`，以末条有效 `sourceMappingURL` 解析外链或含 `charset` 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、局部坏行隔离、`sourceRoot` 路径拼接归并、分级 `sections` 含外部 `url` 与内联 `map` 及环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

在 4000 条配额策略配置与 40 分片渔政端发布目录下，端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。输出包含 `ok`、`quotas`、`removed`、`duplicate_vessels`、`quota_cycles`、`orphan_assets`、`broken_refs`、`sri_issues`、`module_cycles`、`credentials`、`seconds`、`rss_bytes`。
