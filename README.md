# ethicguard

面向高校科研伦理审查门户的表单策略净化器与评审端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node ethicguard.mjs clean examples/forms.json
node ethicguard.mjs audit examples/portal-dist
node ethicguard.mjs bench examples/forms.json examples/portal-dist
```

## 1. 伦理表单策略净化与院系拓扑核查（`clean` / `cleanReviewForms`）

输入为 JSON 对象（含 `forms` 数组），递归净化并统计 `removed: { addresses, headers, keys, policies, tracks }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `auditHookUrl`（审查留痕回调）：仅允许安全公网 `https://` 地址，拒绝相对路径；
  - `consentDocUrl`、`committeeGuideUrl`（同意书与委员会指南入口）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 全部公网 URL 均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/整数主机、IPv6 非公网/回环/ULA/链路本地/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4 与 `64:ff9b:1::/48`/6to4/Teredo 内网地址与原始路径穿越段；协议大小写不敏感。非法字段删除并计入 `removed.addresses`。
- **审查通道白名单**（`reviewTracks` 数组）：去空白转大写后仅允许 `EXEMPT`、`EXPEDITED`、`FULL_BOARD`、`AMENDMENT`、`ANNUAL`，保序去重；非字符串或越界条目剔除并计入 `removed.tracks`。
- **归档密级**（`archiveLevel`）：去首尾空格转小写，仅允许 `public-meta`、`campus-only`、`sealed-10y`；其余剔除并计入 `removed.policies`。
- **门户请求头**（`portalHeaders`）：删保留键（计入 `removed.keys`）；按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **知情同意书与打印样式**：
  - `consentTextHtml`、`riskStatementHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单安全标签与展示属性（`a[href]` 仅留页内锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须通过端点校验），剔除事件属性与行内 `style`，保留文本中合法转义。
  - `reviewPrintCss`：先剥离注释与反斜杠十六进制转义，仅保留安全打印外观声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按院系拓扑核查**：按 `facultyCode` 分组返回字典序排列的 `duplicate_protocols`（规范化 `agendaItems[].protocolNo`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同院系跨表单重号记 `{ facultyCode, protocolNo, forms }`，`forms` 内排序）和 `review_cycles`（`escalateTo` 构成的全部有向简单环，旋转到最小字典序节点开头并闭合为 `[a, ..., a]`，按 `{ facultyCode, cycle }` 排序）。

## 2. 评审端分包审计（`audit` / `auditPortalBundle`）

读取目录根部 `irb-portal-manifest.json`（含 `bundles` 对象），递归遍历子目录：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ bundle, path }`；文件不存在时不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要，仅认可字节长度与摘要均匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `IRB_CRED_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64（含 `charset`）SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、`sourceRoot` 拼接、分级 `sections` 的内联与外链子图及环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 条伦理表单策略与 40 分片评审端发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
