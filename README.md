# libguard

面向公共图书馆联盟馆际互借策略配置的安全净化器，以及借阅台 OPAC 前端静态分包清单与 SourceMap v3 逆向审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node libguard.mjs clean examples/ill-policies.json
node libguard.mjs audit examples/opac-dist
node libguard.mjs bench examples/ill-policies.json examples/opac-dist
```

## 1. 馆际互借策略净化与分馆拓扑核查（`clean` / `cleanPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, headers, keys, policies, tiers }`：
- **原型链键剥离**：递归删除任意层级对象中的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `illRelayUrl`（馆际互借服务端中继网关）：仅允许安全公网 `https://` 地址（允许大小写协议头如 `HTTPS://`），拒绝相对路径；
  - `catalogLinkUrl`、`readingRoomUrl`（馆藏目录与数字阅览室地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa` 后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/缩写与单整数十进制主机、IPv6 非公网/回环/ULA/链路本地/`::`/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48` 本地段/6to4/Teredo 内网地址以及原始与规范化路径穿越段；保留合规公网大小写 `HTTPS://` 与公网 IPv6。非法字段删除并计入 `removed.addresses`。
- **借阅权限层级**（`loanTiers` 数组）：仅允许去首尾空白转大写后属于 `GENERAL`、`RARE_BOOK`、`PERIODICAL`、`MEDIA`、`INTERLIBRARY` 的字符串项，保序去重；非字符串或不在白名单内的条目剔除并计入 `removed.tiers`。
- **复制外借策略**（`copyPolicy`）：去首尾空白转小写，仅允许 `onsite-only`、`home-14d`、`digital-drm`；其余值或非字符串剔除并计入 `removed.policies`。
- **检索网关请求头**（`opacHeaders`）：先剔除保留键（计入 `removed.keys`）；对其余键按大小写不敏感查重，重名头全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **读者须知富文本与自助借阅机样式**：
  - `readerNoticeHtml`、`copyrightTipHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单安全标签与安全展示属性（`class`/`lang`/`title` 与 `img[alt]`，`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全站内/公网端点，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`，同时保留合法转义文本。
  - `kioskNoticeCss`：先剥离 CSS 注释并还原反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按分馆拓扑核查**：按 `branchId` 分组输出：
  - `duplicate_callnos`：规范化各策略 `holdings[].callNumber`（去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写），同分馆跨策略出现重复时记 `{ branchId, callNumber, policies }`，组内 `policies` 升序排列，整体按 `(branchId, callNumber)` 字典序排序；
  - `routing_cycles`：由同分馆内各策略 `relayLibraries` 构成的全部有向简单环，每个环旋转至字典序最小节点开头并在末尾闭合 `[a, ..., a]`，输出 `{ branchId, cycle }` 并按 `[branchId, ...cycle]` 字典序排序。

## 2. 借阅台前端静态分包审计（`audit` / `auditOpacDist`）

读取发布目录根部 `opac-client-manifest.json`（含 `chunks` 对象），递归扫描全部子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 路径非法/越界或文件缺失记 `{ chunk, path }`；缺失文件仅报 `broken_refs`，不得重复报入 `sri_issues`。
- **多摘要强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要列表；仅认可标准 base64 且字节长度与摘要匹配（32/48/64 字节）的 `sha256`/`sha384`/`sha512`，命中任一合规强摘要即通过，否则区分 `missing`、`mismatch`、`weak_algorithm`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的普通文件（排除清单本身及 `.map` 文件），按相对路径字典序排列。
- **模块依赖环**（`module_cycles`）：由清单各 chunk 的 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `LIB_API_[A-Z0-9]{16,}`，依据最末条有效 `sourceMappingURL` 解析外链或含 `charset` 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、混合内联 `map` 与外部 `url` 的分级 `sections`、环保护及 `sourceRoot` 正确拼接归并），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并对照 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 条策略配置与 40 分片发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
