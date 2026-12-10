# vertiguard

面向城市低空物流无人机起降场准入策略与空域须知的安全净化器，以及站端控制台前端分包清单与 SourceMap v3 逆向审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node vertiguard.mjs clean examples/vertiports.json
node vertiguard.mjs audit examples/vertiport-ui-dist
node vertiguard.mjs bench examples/vertiports.json examples/vertiport-ui-dist
node --test tests/test_basic.mjs
```

## 1. 起降场准入策略净化与空域拓扑核查（`clean` / `cleanVertiports`）

输入为 JSON 对象（含 `vertiports` 数组），递归净化并统计 `removed: { addresses, classes, headers, keys, policies }`，返回 `{ ok: true, config, removed, duplicate_pads, corridor_cycles }`：
- **原型链键剥离**：递归删除各级对象中的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化低空端点校验**：
  - `utmClearanceUrl`（空管放行回调地址）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `corridorMapUrl`、`padNoticeUrl`（航路图与起降坪须知地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均保留合规的大小写协议头（如 `HTTPS://`）与合规公网 IPv6 地址，同时禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、含通配符 `*` 主机、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/单整数十进制/简写 IPv4 主机、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/文档段/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4/本地 NAT64 `64:ff9b:1::/48`/6to4/Teredo 私有 IPv4 封装地址以及原始或解码后的路径穿越段。非法字段删除并计入 `removed.addresses`。
- **起降坪等级白名单**（`padClasses` 数组）：仅允许去首尾空白转大写后属于 `ROOFTOP`、`HUB_CARGO`、`MEDICAL_PAD`、`EMERGENCY`、`SUBURBAN` 的字符串，保序去重；非字符串或不在白名单内的条目剔除并计入 `removed.classes`。
- **空地通信链路协议**（`linkProto`）：去首尾空白转小写，仅允许 `5g-a-utm`、`v2x-direct`、`sat-backup`；其余值或非字符串剔除并计入 `removed.policies`。
- **塔台自定义请求头**（`towerHeaders`）：删除保留键（计入 `removed.keys`）；对其余头按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **空域须知富文本与站端面板样式**：
  - `airspaceTipHtml`、`padRuleHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树（`script`/`style`/`svg`/`iframe`/`template`/`math` 等），保留合法转义文本与白名单安全标签及安全展示属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内路径、`img[src]` 须通过端点校验），剔除所有 `on*` 事件属性与行内 `style`。
  - `padPanelCss`：先剥离 `/* ... */` 注释并还原 CSS 反斜杠十六进制转义，仅保留安全外观属性声明（`color`/`background-color`/`border-color`/`font-size`/`font-weight`/`text-align`/`padding`/`margin`/`border-radius`/`line-height`/`opacity`），剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按城市空域分区拓扑核查**：按 `citySector` 分组返回字典序排列的 `duplicate_pads`（规范化 `pads` 数组中的 `padCode`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同分区出现 2 次及以上记 `{ citySector, padCode, vertiports }` 且 `vertiports` 升序排列）与 `corridor_cycles`（由 `handoffPads` 构成的全部有向简单环，最小字典序节点开头且带闭合尾节点 `[a, ..., a]`，按 `[citySector, ...cycle]` 排序输出 `{ citySector, cycle }`）。

## 2. 站端前端分包清单与 SourceMap v3 逆向审计（`audit` / `auditVertiportDist`）

读取目录根部 `vertiport-ui-manifest.json`（含 `chunks` 对象），返回 `{ ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations }`：
- **递归扫描与断链越界**（`broken_refs`）：递归遍历目录及其子目录，`file` 或 `assets` 缺失或路径越界记 `{ chunk, path }`（按字典序去重排序）；文件不存在或越界时不得重复报入 `sri_issues`。
- **严格多摘要强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要，仅认可解码字节长度（32/48/64）与标准 base64 编码及文件哈希一致的 `sha256`/`sha384`/`sha512` 摘要；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资源**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map` 伴生文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化闭合有向简单环（最小字典序节点开头，元组排序）。
- **凭据逆向溯源**（`credential_locations`）：扫描引用脚本（`.mjs`/`.cjs`/`.js`）中的 `/\bVERT_SEC_[A-Z\d]{16,}\b/g`，以最后一个有效 `sourceMappingURL` 解析外链或含 `charset` 的内联 base64 SourceMap v3（支持多行跨行 VLQ 累加、负 VLQ、局部坏行隔离、分级 `sections` 含外部 `url` 与内联 `map`、`sourceRoot` 路径拼接归并及环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }`，并对照 `sourcesContent` 原位核对 `confirmed`。

## 3. 性能与内存基准（`bench` / `benchmark`）

4000 条起降场准入策略与 40 个站端分片目录下，端到端耗时不超过 0.35 秒、进程峰值常驻内存（`rss_bytes`）不超过 128 MiB。
