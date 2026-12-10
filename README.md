# liftguard

面向电梯特种设备维保巡检策略的安全净化器、应急救援提示净化工具与维保端静态分包及 SourceMap v3 逆向审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node liftguard.mjs clean examples/elevator-policies.json
node liftguard.mjs audit examples/maint-bundle
node liftguard.mjs bench examples/elevator-policies.json examples/maint-bundle
```

## 1. 维保巡检策略净化与楼宇拓扑核查（`clean` / `cleanElevatorPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { addresses, scopes, headers, keys, policies }`：
- **原型链保留键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `rescueWebhookUrl`（应急救援联动回调地址）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `inspectionGuideUrl`、`shaftNoticeUrl`（维保巡检作业指引与井道/轿厢现场告示地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 保留大小写协议写法（如 `HTTPS://`）与合规公网 IPv6（含映射公网 IPv4 的 `::ffff:` 地址），禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.localhost`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/短写与单整数十进制主机、IPv6 未指定 `::`/回环 `::1`/ULA/链路本地/文档段/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址及原始或经多层编码的路径穿越段。非法字段删除并计入 `removed.addresses`。
- **维保作业范围白名单**（`serviceScopes` 数组）：仅允许去首尾空白转大写后属于 `ROUTINE`、`QUARTERLY`、`ANNUAL`、`RESCUE`、`MODERNIZE` 的字符串，保序去重；非字符串或非白名单条目剔除并计入 `removed.scopes`。
- **故障响应等级白名单**（`faultTier`）：去首尾空白转小写，仅允许 `trapped-p0`、`door-p1`、`sensor-p2`；其余值（含非字符串）剔除并计入 `removed.policies`。
- **网关自定义请求头**（`gatewayHeaders`）：删除保留键（计入 `removed.keys`）；按大小写不敏感检查重名头，重名键全部剔除，同时剔除键或值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **应急救援提示与轿厢横幅样式**：
  - `rescueTipHtml`、`maintenanceNoteHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，保留合法转义文本与白名单安全标签及安全展示属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`。
  - `cabinBannerCss`：循环剥离注释并解析反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按楼宇拓扑核查**：按 `buildingCode` 分组返回字典序排列的 `duplicate_elevators`（规范化 `elevators[].elevatorRegNo`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同楼宇出现重复时记 `{ buildingCode, elevatorRegNo, policies }` 且每组 `policies` 升序排列）和 `dispatch_cycles`（由 `escalateTeams` 构成的全部有向简单环，旋转为最小字典序节点开头且含闭合尾节点 `[a, ..., a]` 后按 `[buildingCode, ...cycle]` 排序，记 `{ buildingCode, cycle }`）。

## 2. 维保端静态分包与 SourceMap v3 逆向审计（`audit` / `auditMaintBundle`）

读取目录根部 `elevator-app-manifest.json`（含 `chunks` 对象），递归扫描全部子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；`file` 缺失或越界时不得复报入 `sri_issues`。
- **多摘要强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验空白分隔的 `integrity`，严格验证 `sha256`/`sha384`/`sha512` 字节长度与标准 base64 摘要匹配；弱算法与有效强算法共存时通过，含强算法令牌但无一匹配记 `mismatch`，仅含弱算法（`md2`/`md5`/`sha1`）记 `weak_algorithm`，空或缺失记 `missing`，其余格式非法记 `malformed`。
- **孤儿资源**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map` 文件），按字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本（`.mjs`/`.cjs`/`.js`）中的 `LIFT_SEC_[A-Z0-9]{16,}`，以最后一个合法 `sourceMappingURL` 解析外链或含可选 `charset` 的内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 含外部 `url` 与内联 `map`、`sourceRoot` 拼接归并及循环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 条维保巡检策略配置与 40 分片维保端发布目录下，端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
