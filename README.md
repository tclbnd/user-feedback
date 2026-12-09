# certguard

面向电子证照签发与核验策略的安全净化器及核验端微应用静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node certguard.mjs clean examples/policies.json
node certguard.mjs audit examples/verify-dist
node certguard.mjs bench examples/policies.json examples/verify-dist
```

## 1. 证照策略净化与机关拓扑核查（`clean` / `cleanPolicies`）

输入为 JSON 对象（含 `policies` 数组），递归净化并统计 `removed: { endpoints, scopes, headers, keys, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `ocspUrl`（在线证书状态查询）：仅允许公网 `https://` 地址，拒绝相对路径；
  - `verifyPageUrl`、`revocationListUrl`：允许安全站内相对路径或公网 `https://` 地址；
  - 全部端点禁止反斜杠、控制/零宽/空白字符、`//`、多层 URL 编码后的 `.`/`..` 穿越、凭据、本地域名后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及非标准十进制伪装主机、IPv6 非原生公网单播地址（含 `::`/`::1`/`::ffff:`/NAT64/6to4/Teredo/ULA/链路本地）。非法字段删除并计入 `removed.endpoints`。
- **信任范围校验**（`trustScopes`）：仅允许 `IDENTITY`、`LICENSE`、`TAX`、`NOTARY`、`EDUCATION`（去空白转大写保序去重），非法项计入 `removed.scopes`。
- **签章算法**（`sealAlg`）：去空白转小写，仅允许 `sm2-sm3`、`ecdsa-p256`、`ed25519`，其余剔除并计入 `removed.policies`。
- **网关请求头**（`gatewayHeaders`）：删保留键计入 `removed.keys`；按大小写不敏感查重名头全部剔除，同时剔除非法头名、含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **核验说明与印章样式**：
  - `verifyNoticeHtml`、`legalFooterHtml`：多轮实体解码至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单标签与安全属性（`a[href]` 仅留安全锚点 `#[\w.-]+` 或通过端点校验的地址，`img[src]` 须通过端点校验），丢弃事件属性与行内 `style`。
  - `stampCss`：先剥离注释与反斜杠十六进制转义，仅保留白名单外观声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按发证机关拓扑核查**：按 `authority` 分组输出字典序排列的 `duplicate_serials`（规范化 `serialNo`：去空白、连续空白转 `-`、折叠 `-`、转大写，同机关多条策略重号记 `{ authority, serialNo, policyIds }`）与 `issuer_cycles`（`trustChain` 有向简单环旋转最小节点开头并按 `{ authority, cycle }` 排序）。

## 2. 核验端微应用分包审计（`audit` / `auditVerifyBundle`）

读取目录根部 `cert-verify-manifest.json`（含 `chunks` 对象）：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失文件不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，仅认可字节长度与摘要匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `CERT_KEY_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 条策略配置与多块核验分包目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
