# heatguard

面向城市供热管网换热站调度策略的安全净化工具与热力端前端分包静态审计工具。需要 Node.js 20+，零第三方依赖。

```sh
node --test tests/test_basic.mjs
node heatguard.mjs clean examples/heating-policies.json
node heatguard.mjs audit examples/thermal-dist
node heatguard.mjs bench examples/heating-policies.json examples/thermal-dist
```

## 1. 换热站调度策略净化与片区拓扑巡检（`clean` / `cleanHeatingPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, modes, headers, keys, policies }`：
- **原型链键剥离**：递归删除整份配置各层级的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `boilerDispatchUrl`（热源锅炉房调度指令端点）：仅允许安全公网 `https://` 地址（允许大小写协议如 `HTTPS://` 与合规公网 IPv6），拒绝相对路径；
  - `outageNoticeUrl`、`tempCurveUrl`（停暖通知页与供回水温度曲线页端点）：允许安全站内相对路径（单 `/` 开头，不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网地址均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/文档网段/保留段以及八进制/十六进制/单整数十进制/简写 IPv4 主机、IPv6 非公网/未指定 `::`/回环 `::1`/ULA/链路本地/多播/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址与多层编码路径穿越。非法字段删除并计入 `removed.addresses`。
- **供暖模式白名单**（`supplyModes` 数组）：仅允许去首尾空白转大写后属于 `NORMAL`、`COLD_SNAP`、`PEAK_SHAVE`、`MAINTENANCE`、`BYPASS` 的字符串，保序去重；非字符串或非法项剔除并计入 `removed.modes`。
- **管网回路策略**（`pipeLoop`）：去首尾空白转小写，仅允许 `primary-steam`、`primary-water`、`secondary-zone`；其余值或非字符串剔除并计入 `removed.policies`。
- **热力调度请求头**（`opsHeaders`）：删除保留键（计入 `removed.keys`，不参与重名统计）；按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **停暖通知与公告样式净化**：
  - `outageBodyHtml`、`valveAlertHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，保留合法转义文本与安全展示标签及属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全公网/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`。
  - `boardStyleCss`：先剥离注释并还原反斜杠十六进制转义（含解码后二次去注释），仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **片区拓扑核查**：按 `districtCode` 分组返回字典序排列的 `duplicate_stations`（规范化 `stations[].stationTag`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，单条策略内去重，同片区跨策略重号记 `{ districtCode, stationTag, policies }` 且 `policies` 排序）和 `thermal_cycles`（由 `downstreamSubs` 构成的全部有向简单环，含闭合尾节点、最小字典序节点旋转开头 `[a, ..., a]` 后按 `{ districtCode, cycle }` 排序）。

## 2. 热力端前端发布包审计（`audit` / `auditThermalDist`）

读取目录根部 `district-ops-manifest.json`（含 `chunks` 对象），递归遍历全部子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失或越界文件仅记入 `broken_refs`，不得重复报入 `sri_issues`。
- **严格强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要；仅认可标准 base64 编码且字节长度与摘要严格匹配的 `sha256`（32B）/`sha384`（48B）/`sha512`（64B）；区分 `missing`、`mismatch`、`weak_algorithm`、`malformed`。
- **孤儿资源**（`orphan_assets`）：未被清单引用的常规文件（排除 `district-ops-manifest.json` 及 `.map` 文件），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向溯源**（`credential_locations`）：扫描引用脚本中的 `HEAT_SEC_[A-Z0-9]{16,}`，依据最末条 `sourceMappingURL` 解析外链或含可选 charset 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、含外部 `url` 与内联 `map` 的分级 `sections`、`sourceRoot` 路径拼接归并与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并对照 `sourcesContent` 原位核实 `confirmed`。

## 3. 性能与内存基准（`bench`）

4000 条换热站调度策略与 40 分片热力端发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
