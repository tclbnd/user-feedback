# gridguard

面向微电网储能调度策略与告警看板样式的安全净化器，以及集控台前端静态分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node gridguard.mjs clean examples/stations.json
node gridguard.mjs audit examples/grid-dist
node gridguard.mjs bench examples/stations.json examples/grid-dist
```

## 1. 储能调度策略净化与电网分区拓扑核查（`clean` / `cleanGridConfig`）

输入为 JSON 对象（含 `stations` 数组），递归净化并统计 `removed: { endpoints, modes, headers, keys, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点校验**：
  - `dispatchHookUrl`（电网调度指令异步回调）：仅允许公网 `https://` 地址，拒绝站内相对路径；
  - `topologyViewUrl`、`curveReportUrl`（接线拓扑页与负荷曲线报告链接）：允许安全站内相对路径或公网 `https://` 地址；
  - 全部端点禁止反斜杠、控制/零宽/空白字符、`//`、多层 URL 编码后的 `.`/`..` 穿越、凭据、本地域名后缀、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及非标准十进制伪装主机、IPv6 非原生公网单播地址（含 `::`/`::1`/`::ffff:`/NAT64/6to4/Teredo/ULA/链路本地）。非法字段删除并计入 `removed.endpoints`。
- **允许调度模式**（`dispatchModes`）：仅允许 `PEAK_SHAVE`、`FREQ_REG`、`ISLAND`、`BLACK_START`、`STANDBY`（去空白转大写保序去重），非法项计入 `removed.modes`。
- **遥控指令签名算法**（`cmdSigAlg`）：去空白转小写，仅允许 `ed25519`、`es256`、`sm2-sm3`，其余剔除并计入 `removed.policies`。
- **集控网关透传头**（`emsHeaders`）：删保留键计入 `removed.keys`；按大小写不敏感查重名头全部剔除，同时剔除含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **告警看板富文本与样式**：
  - `alarmBoardHtml`、`shiftNoteHtml`：多轮实体解码至不动点，剥离注释、CDATA、声明与危险标签子树，仅留白名单标签与安全属性（`a[href]` 仅留安全锚点 `#[\w.-]+` 或通过端点校验的地址，`img[src]` 须通过端点校验），丢弃事件属性与行内 `style`。
  - `boardCss`：先剥离注释与反斜杠十六进制转义，仅保留白名单外观声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **按电网分区维度拓扑核查**：按 `zone` 分组输出字典序排列的 `duplicate_feeders`（规范化 `feederCode`：去空白、连续空白转 `-`、折叠 `-`、转大写，同分区重名记 `{ zone, feederCode, stationIds }`）与 `interconnect_cycles`（`backupFor` 有向简单环旋转最小节点开头并按 `{ zone, cycle }` 排序）。

## 2. 集控台静态分包审计（`audit` / `auditGridUi`）

读取目录根部 `grid-ui-manifest.json`（含 `bundles` 对象）：
- **断链与越界**（`broken_refs`）：`script` 或 `assets` 缺失或越界记 `{ bundle, path }`；缺失文件不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `script` 存在时校验 `sri`，仅认可字节长度与摘要匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `GRID_KEY_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 性能目标（`bench`）

4000 座站点策略与 40 分片集控台前端目录下端到端耗时不超过 0.35 秒、峰值内存占用不超过 128 MiB。
