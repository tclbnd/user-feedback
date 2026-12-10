# shipguard

面向跨境海运船舶压载水合规策略的安全净化工具与船务端前端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs tests/test_extended.mjs
node shipguard.mjs clean examples/ballast-policies.json
node shipguard.mjs audit examples/vessel-dist
node shipguard.mjs bench examples/ballast-policies.json examples/vessel-dist
```

## 1. 压载水合规策略净化与船队拓扑核查（`clean` / `cleanBallastPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, modes, headers, keys, policies }`：
- **原型链键剥离**：递归删除整份配置各层级的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `pscReportUrl`（港口国检查报告服务端回传地址）：仅允许安全公网 `https://` 地址（保留大小写协议如 `HTTPS://` 与合规公网 IPv6），拒绝相对路径；
  - `ballastLogUrl`、`portRuleUrl`（压载水日志与港口规则链接）：允许安全站内相对路径（单 `/` 开头，不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/文档与保留段及八进制/十六进制/单整数十进制/简写 IPv4 主机、IPv6 非公网/未指定 `::`/回环 `::1`/ULA/链路本地/多播/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址以及原始与编码路径穿越段。非法字段删除并计入 `removed.addresses`。
- **压载水处理模式白名单**（`treatmentModes` 数组）：仅允许去首尾空白转大写后属于 `UV_FILTER`、`ELECTRO_CHLOR`、`EXCHANGE_D1`、`RECEPTION`、`EXEMPT` 的字符串，保序去重；非字符串或非法项剔除并计入 `removed.modes`。
- **国际海事组织合规标准**（`imoStandard`）：去首尾空白转小写，仅允许 `d1-exchange`、`d2-discharge`、`emergency-hold`；其余值或非字符串剔除并计入 `removed.policies`。
- **船务请求头**（`maritimeHeaders`）：删除保留键（计入 `removed.keys`，不参与重名统计）；按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **港口国检查提示与驾驶台样式抗变异净化**：
  - `pscHintHtml`、`crewNoticeHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，保留合法转义文本与安全展示标签及属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`。
  - `bridgeSheetCss`：多轮剥离注释并还原反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按船队拓扑核查**：按 `fleetCode` 分组返回字典序排列的 `duplicate_vessels`（规范化 `vessels[].imoNumber`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同策略内去重，同船队跨策略重号记 `{ fleetCode, imoNumber, policies }` 且每组 `policies` 字典序排列）与 `voyage_cycles`（`nextPorts` 构成的全部有向简单环，含闭合尾节点、最小字典序节点旋转开头 `[a, ..., a]` 后按 `{ fleetCode, cycle }` 排序）。

## 2. 船务端静态分包审计（`audit` / `auditVesselDist`）

读取目录根部 `vessel-app-manifest.json`（含 `chunks` 对象），递归遍历全部子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`（`path` 保留清单中原始写法）；缺失或越界文件仅报 `broken_refs`，不得重复报入 `sri_issues`。
- **递归子目录与嵌套清单**：从根 `vessel-app-manifest.json` 出发递归遍历全部子目录，并合并各子目录内 `vessel-app-manifest.json` 的 `chunks`（相对路径以该清单所在目录为基准解析）。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要；仅认可标准 base64 且字节长度与摘要严格匹配的 `sha256`（32B）/`sha384`（48B）/`sha512`（64B）；区分 `missing`、`mismatch`、`weak_algorithm`、`malformed`。
- **孤儿资源**（`orphan_assets`）：未被任何清单引用的常规文件（排除各级 `vessel-app-manifest.json` 与 `.map` 文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports`（可为 chunk id、相对文件路径或 `{ id, file }`）构成的全部规范化有向简单环，含闭合尾节点并按最小字典序旋转归一后字典序排列。
- **凭据逆向溯源**（`credential_locations`）：扫描存在且通过完整性/断链检查的引用脚本中的 `SHIP_PASS_[A-Z0-9]{16,}`，依据最末条有效 `sourceMappingURL` 解析外链或含可选 charset 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、含外部 `url` 与内联 `map` 的分级 `sections`、`sourceRoot` 路径拼接归并与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }`（`file` 为相对审计根目录的脚本路径）并对照 `sourcesContent` 原位核实 `confirmed`。

## 3. 性能与内存基准（`bench`）

4000 条压载水合规策略配置与 40 分片船务端发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
