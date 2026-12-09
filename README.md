# lexguard

面向律师事务所案件卷宗外链策略的安全净化器与律所端前端分包发布审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node lexguard.mjs clean examples/matters.json
node lexguard.mjs audit examples/counsel-dist
node lexguard.mjs bench examples/matters.json examples/counsel-dist
```

## 1. 案件卷宗策略净化与分所拓扑核查（`clean` / `cleanMatterPolicies`）

输入为 JSON 对象（含 `matters` 数组），递归净化并统计 `removed: { addresses, levels, headers, keys, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `courtFilingUrl`（法院电子送达/立案外链）：仅允许安全公网 `https://` 地址，拒绝站内相对路径；
  - `docketViewUrl`、`clauseRefUrl`（卷宗阅览与法条引用地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 保留合规大小写协议（如 `HTTPS://`）与合规公网 IPv6（含映射公网 IPv4），并统一禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/单整数十进制等非标准数字主机、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4 私有 IPv4/Teredo 私有 IPv4 以及原始或编码路径穿越段。非法字段删除并计入 `removed.addresses`。
- **保密特权级别白名单**（`privilegeLevels` 数组）：仅允许去首尾空白转大写后属于 `PUBLIC`、`CLIENT_ONLY`、`ATTORNEY_WORK`、`SEALED`、`COURT_ORDER` 的字符串，保序去重；非字符串或白名单外条目剔除并计入 `removed.levels`。
- **法定保管策略**（`retentionRule`）：去首尾空白转小写，仅允许 `statute-5y`、`statute-20y`、`permanent`；其余或非字符串条目删除并计入 `removed.policies`。
- **文书系统请求头**（`dmsHeaders`）：先剥离保留键计入 `removed.keys`（不参与重名计数）；再按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **法律文书批注与打印样式**：
  - `briefNoteHtml`、`redactionNoticeHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单安全标签与属性（保留合法转义文本与安全展示属性 `class`/`lang`/`title` 及 `img[alt]`，`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`。
  - `docketPrintCss`：循环剥离注释并解码反斜杠十六进制与单字符转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按分所拓扑核查**：按 `officeCode` 分组返回字典序排列的 `duplicate_dockets`（规范化 `dockets[].docketNo`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同分所多个案件策略共享同一规范化卷宗号记 `{ officeCode, docketNo, matters }` 且 `matters` 按案件编号升序排列）与 `conflict_cycles`（由 `relatedMatters` 在同分所内构成的全部有向简单环，旋转最小节点开头并闭合 `[a, ..., a]` 后按 `[officeCode, ...cycle]` 排序）。

## 2. 律所端静态分包审计（`audit` / `auditCounselBundle`）

读取目录根部 `counsel-ui-manifest.json`（含 `chunks` 对象），递归扫描全部子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或路径越界记 `{ chunk, path }`；`file` 缺失或越界时不得重复报入 `sri_issues`。
- **多摘要强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要；仅认可字节长度与规范 base64 摘要均匹配的 `sha256`/`sha384`/`sha512`，区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身与 `.map` 文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向溯源**（`credential_locations`）：扫描被引用脚本中的 `LEX_CRED_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或含 charset 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 含外部 `url` 与内联 `map`、`sourceRoot` 拼接归并及环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 联合基准目标（`bench`）

4000 条案件卷宗策略配置与 40 分片律所端发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
