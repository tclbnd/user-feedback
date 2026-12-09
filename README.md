# trialguard

面向跨境临床试验 EDC 表单策略与随访说明的安全净化器，以及随访门户前端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node trialguard.mjs clean examples/trials.json
node trialguard.mjs audit examples/trial-dist
node trialguard.mjs bench examples/trials.json examples/trial-dist
```

## 1. 临床试验表单策略净化与申办方拓扑核查（`clean` / `cleanTrialConfig`）

输入为 JSON 对象（含 `trials` 数组），递归净化并统计 `removed: { endpoints, phases, headers, keys, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `edcWebhookUrl`（EDC 数据采集异步回调地址）：仅允许公网 `https://` 地址，拒绝站内相对路径；
  - `consentViewUrl`、`visitGuideUrl`（知情同意书页面与随访指南链接）：允许安全站内相对路径或公网 `https://` 地址；
  - 全部端点禁止反斜杠、控制/零宽/空白字符、`//`、多层 URL 编码后的 `.`/`..` 穿越、凭据、本地域名后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及非标准十进制伪装主机、IPv6 非原生公网单播地址（含 `::`/`::1`/`::ffff:`/NAT64/6to4/Teredo/ULA/链路本地）。非法字段删除并计入 `removed.endpoints`。
- **允许试验阶段**（`trialPhases`）：仅允许 `PHASE_I`、`PHASE_II`、`PHASE_III`、`PHASE_IV`、`PILOT`（去空白转大写保序去重），非法项计入 `removed.phases`。
- **电子签名合规算法**（`eSignAlg`）：去空白转小写，仅允许 `ed25519`、`es256`、`rsa-pss-sha256`，其余剔除并计入 `removed.policies`。
- **临床网关透传头**（`edcHeaders`）：删保留键计入 `removed.keys`；按大小写不敏感查重名头全部剔除，同时剔除含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **知情同意书富文本与表单样式**：
  - `consentHtml`、`visitNoteHtml`：多轮实体解码至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单标签与安全属性（`a[href]` 仅留安全锚点 `#[\w.-]+` 或通过端点校验的地址，`img[src]` 须通过端点校验），丢弃事件属性与行内 `style`。
  - `formCss`：先剥离注释与反斜杠十六进制转义，仅保留白名单外观声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按申办方维度拓扑核查**：按 `sponsor` 分组输出字典序排列的 `duplicate_crfs`（规范化 `crfCode`：去空白、连续空白转 `-`、折叠 `-`、转大写，同申办方重名记 `{ sponsor, crfCode, trialIds }`）与 `visit_cycles`（`visitDeps` 有向简单环旋转最小节点开头并按 `{ sponsor, cycle }` 排序）。

## 2. 随访门户静态分包审计（`audit` / `auditTrialUi`）

读取目录根部 `trial-ui-manifest.json`（含 `chunks` 对象）：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；缺失文件不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，仅认可字节长度与摘要匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `EDC_KEY_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 性能目标（`bench`）

4000 份临床试验策略与 40 分片随访门户目录下端到端耗时不超过 0.35 秒、峰值内存占用不超过 128 MiB。
