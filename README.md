# ledgerguard

面向云原生财务报表审批策略与凭证批注的安全净化器，以及财务门户前端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node ledgerguard.mjs clean examples/ledgers.json
node ledgerguard.mjs audit examples/finance-dist
node ledgerguard.mjs bench examples/ledgers.json examples/finance-dist
```

## 1. 财务报表审批策略净化与账套拓扑核查（`clean` / `cleanLedgerConfig`）

输入为 JSON 对象（含 `ledgers` 数组），递归净化并统计 `removed: { urls, currencies, headers, keys, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `erpCallbackUrl`（ERP 过账异步回调地址）：仅允许公网 `https://` 地址，拒绝站内相对路径；
  - `voucherViewUrl`、`attachmentUrl`（凭证详情页与电子发票附件链接）：允许安全站内相对路径或公网 `https://` 地址；
  - 全部端点禁止反斜杠、控制/零宽/空白字符、`//`、多层 URL 编码后的 `.`/`..` 穿越、凭据、本地域名后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及非标准十进制伪装主机、IPv6 非原生公网单播地址（含 `::`/`::1`/`::ffff:`/NAT64/6to4/Teredo/ULA/链路本地）。非法字段删除并计入 `removed.urls`。
- **允许币种白名单**（`allowedCurrencies`）：仅允许 `CNY`、`USD`、`EUR`、`GBP`、`JPY`、`HKD`、`SGD`（去空白转大写保序去重），非法项计入 `removed.currencies`。
- **电子凭证签名算法**（`signAlg`）：去空白转小写，仅允许 `ed25519`、`es256`、`sm2-sm3`，其余剔除并计入 `removed.policies`。
- **财务网关透传头**（`erpHeaders`）：删保留键计入 `removed.keys`；按大小写不敏感查重名头全部剔除，同时剔除含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **凭证批注富文本与报表样式**：
  - `memoHtml`、`footnoteHtml`：多轮实体解码至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单标签与安全属性（`a[href]` 仅留安全锚点 `#[\w.-]+` 或通过端点校验的地址，`img[src]` 须通过端点校验），丢弃事件属性与行内 `style`。
  - `reportCss`：先剥离注释与反斜杠十六进制转义，仅保留白名单外观声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按账套主体维度拓扑核查**：按 `entity` 分组输出字典序排列的 `duplicate_vouchers`（规范化 `voucherNo`：去空白、连续空白转 `-`、折叠 `-`、转大写，同账套重名记 `{ entity, voucherNo, ledgerIds }`）与 `approval_cycles`（`approvalsFrom` 有向简单环旋转最小节点开头并按 `{ entity, cycle }` 排序）。

## 2. 财务门户静态分包审计（`audit` / `auditFinanceUi`）

读取目录根部 `finance-ui-manifest.json`（含 `chunks` 对象）：
- **断链与越界**（`broken_refs`）：`entry` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失文件不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `entry` 存在时校验 `digest`，仅认可字节长度与摘要匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `deps` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `ERP_KEY_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 性能目标（`bench`）

4000 份财务审批策略与 40 分片门户前端目录下端到端耗时不超过 0.35 秒、峰值内存占用不超过 128 MiB。
