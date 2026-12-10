# resguard

面向证券投研研报分发策略配置的安全净化器与机构端研报门户分包审计工具。运行环境要求 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node resguard.mjs clean examples/policies.json
node resguard.mjs audit examples/portal-dist
node resguard.mjs bench examples/policies.json examples/portal-dist
```

## 1. 研报分发策略净化与投研台拓扑核查（`clean` / `cleanResearchPolicies`）

输入为 JSON 对象（包含 `policies` 数组），递归净化并输出统计计数 `removed: { addresses, headers, keys, policies, tiers }`：

- **原型链保留键剥离**：递归删除任意层级的 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，杜绝原型污染。
- **差异化端点校验**：
  - `complianceFeedUrl`（合规备案推送地址）：仅允许安全公网 `https://` 地址（允许大小写协议如 `HTTPS://`），拒绝站内相对路径；
  - `reportPdfUrl`、`analystBioUrl`（研报正文与分析师履历地址）：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址；
  - 所有公网地址均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.home.arpa`、IPv4 私网/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/缩略/单整数十进制 IPv4 写法、IPv6 非公网/`::`/`::1`/ULA/链路本地/`::ffff:` 映射私网 IPv4/NAT64 `64:ff9b::/96` 映射私网与 `64:ff9b:1::/48` 本地前缀/6to4/Teredo 内网地址，以及原始路径与多层编码路径穿越；保留合规大写 `HTTPS://` 与合规公网 IPv6。非法地址删除该字段并计入 `removed.addresses`。
- **客户分级白名单**（`clientTiers` 数组）：去首尾空白转大写，仅允许 `RETAIL`、`PRO_INVESTOR`、`INSTITUTIONAL`、`SOVEREIGN`、`INTERNAL` 并保序去重；非字符串或非白名单条目剔除并计入 `removed.tiers`。
- **评级体系校验**（`ratingScale`）：去首尾空白转小写，仅允许 `buy-hold-sell`、`outperform-3`、`conviction-5`；其余或非字符串剔除并计入 `removed.policies`。
- **机构门户请求头**（`portalHeaders` 对象）：删除保留键并计入 `removed.keys`；按大小写不敏感检查重名头，重名条目全部剔除，同时剔除键或值包含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **免责声明富文本与水印样式净化**：
  - `disclaimerHtml`、`footnoteHtml`：多轮递归解码 HTML 实体至不动点，清除注释、CDATA、声明及危险标签子树（`script`/`style`/`svg`/`iframe`/`math`/`template` 等），仅保留安全白名单标签与展示属性（`class`/`lang`/`title`、`img[alt]`、`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全站点/公网地址、`img[src]` 须通过端点校验），剔除事件属性与行内 `style`，同时保留合法转义文本。
  - `watermarkCss`：剥离 CSS 注释并还原反斜杠十六进制转义后，仅留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 及危险协议值。
- **按投研台拓扑核查**：按 `deskCode` 分组返回字典序排列的 `duplicate_reports`（读取策略 `reports` 数组中 `reportCode`，规范化为去首尾空白、连续空白转 `-`、折叠连续 `-`、转大写，同 `deskCode` 跨策略重复记 `{ deskCode, reportCode, policies }`，其中 `policies` 升序排列）与 `citation_cycles`（由同 `deskCode` 策略间 `citedReports` 构成的全部有向简单环，旋转为字典序最小节点开头且含闭合尾节点 `[a, ..., a]`，按 `{ deskCode, cycle }` 字典序排列）。

## 2. 机构端分包清单审计与 SourceMap v3 逆向溯源（`audit` / `auditPortalDist`）

读取目录根部 `research-portal-manifest.json`（含 `chunks` 对象），递归扫描全部子目录文件：

- **断链与越界**（`broken_refs`）：`file` 或 `assets` 路径非法/越界或目标文件缺失，记 `{ chunk, path }`；文件缺失或越界时不得重复计入 `sri_issues`。
- **多摘要严格强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，支持空白分隔多摘要声明，仅认可字节长度（32/48/64 字节）与标准 base64 及文件内容哈希均匹配的 `sha256`/`sha384`/`sha512` 任一通过；否则按 `missing`、`mismatch`、`weak_algorithm`、`malformed` 归类。
- **孤儿资源**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map` 映射文件），按字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本（`.mjs`/`.cjs`/`.js`）中的 `RES_TOK_[A-Z0-9]{16,}`，以末条有效 `sourceMappingURL` 指令解析外链映射或含 `charset` 的内联 base64 SourceMap v3（完整支持多行跨行累计、负 VLQ、局部坏行隔离、`sourceRoot` 路径归并、含外部 `url` 与内联 `map` 的分级 `sections` 及循环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }`，并依据 `sourcesContent` 原位核实 `confirmed`。

## 3. 性能与内存基准（`bench`）

4000 条研报分发策略与 40 分片机构端发布目录下，端到端执行耗时不超过 0.35 秒，进程峰值驻留内存不超过 128 MiB。
