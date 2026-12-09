# liveguard

面向低延迟音视频直播间连麦策略的安全净化器与直播控制台 SDK 分包审计工具。需要 Node.js 20+，无第三方依赖。

```sh
node --test tests/test_basic.mjs
node liveguard.mjs clean examples/rooms.json
node liveguard.mjs audit examples/sdk-dist
node liveguard.mjs bench examples/rooms.json examples/sdk-dist
```

## 1. 房间策略净化与中继拓扑核查（`clean` / `cleanRooms`）

输入为 JSON 对象（含 `rooms` 数组），递归净化并统计 `removed: { addresses, headers, keys, origins, policies }`：
- **原型链键剥离**：递归删除 `__proto__`、`constructor`、`prototype` 并计入 `removed.keys`，不得污染对象原型。
- **差异化端点安全校验**：
  - `ingestUrl`（推流与信令入口）：仅允许安全公网 `https://` 或 `wss://` 地址，拒绝相对路径；
  - `playbackUrl`、`webhookUrl`：允许安全站内相对路径（单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及多层 URL 编码后的 `.`/`..` 穿越段）或安全公网 `https://` 地址，拒绝 `wss://`、`http://` 及协议相对 `//`；
  - 全部公网 URL 均禁止内嵌凭据、`localhost`、`.local`/`.internal`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/整数主机、IPv6 非公网/回环/ULA/链路本地/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4/6to4/Teredo 内网地址与原始路径穿越段。非法字段删除并计入 `removed.addresses`。
- **跨域白名单源校验**（`corsOrigins` 数组）：仅允许严格 `https://host[:port]` 公网源（禁止路径、结尾 `/`、查询、片段、凭据、通配符 `*` 及内网主机），统一规范为小写并去除默认 `:443` 后保序去重；非法条目剔除并计入 `removed.origins`。
- **令牌算法策略**（`tokenAlg`）：去首尾空格转小写，仅允许非对称签名 `eddsa`、`es256`、`rs256`；其余（如 `hs256`/`none`/`md5`）剔除并计入 `removed.policies`。
- **信令请求头**（`signalHeaders`）：删保留键（计入 `removed.keys`）；按大小写不敏感查重名头，重名键全部剔除，同时剔除键/值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **弹幕公告与覆盖层样式**：
  - `noticeHtml`、`giftBannerHtml`：多轮递归解码 HTML 实体至不动点，剥离注释、CDATA、声明与危险标签子树，仅保留安全白名单标签与属性（`a[href]` 仅留安全锚点 `#[\w.-]+` 或安全 `https://`/站内地址，`img[src]` 须为安全 `https://`/站内地址），移除事件属性与行内 `style`。
  - `overlayCss`：先剥离注释与反斜杠十六进制转义，仅保留安全外观属性声明，剔除 `@import`、`expression()`、`url()`、`image-set()`、`behavior`、`-moz-binding` 与危险协议值。
- **分区拓扑核查**：按 `region` 分组返回字典序排列的 `duplicate_aliases`（规范化 `streamKeyAlias`：去首尾空格、连续空白转 `-`、折叠连续 `-`、转小写，跨房间冲突记 `{ region, alias, rooms }`）和 `relay_cycles`（`relays` 有向简单环旋转为字典序最小节点开头 `[a, ..., a]` 后按 `{ region, cycle }` 排序）。

## 2. 直播控制台 SDK 发布审计（`audit` / `auditSdk`）

读取目录根部 `live-sdk-manifest.json`（含 `chunks` 对象）：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或越界记 `{ chunk, path }`；文件不存在时不得重复报入 `sri_issues`。
- **强 SRI 校验**（`sri_issues`）：仅当 `file` 存在时校验 `integrity`，仅认可字节长度与摘要完全匹配的 `sha256`/`sha384`/`sha512` 标准 base64；区分 `missing`、`weak_algorithm`、`mismatch`、`malformed`。
- **孤儿资产**（`orphan_assets`）：未被清单引用的文件（排除清单本身及 `.map`），字典序排列。
- **模块依赖环**（`module_cycles`）：由 `imports` 构成的全部规范化有向简单环。
- **凭据逆向定位**（`credential_locations`）：扫描引用脚本中的 `LIVE_KEY_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 解析外链或内联 base64 SourceMap v3（支持多行跨行 VLQ、负 VLQ、坏行隔离、分级 `sections` 与环保护），输出 1-based `{ file, line, column, source, source_line, source_column, confirmed }` 并依据 `sourcesContent` 原位核对 `confirmed`。

## 3. 基准目标（`bench`）

4000 个直播间配置与多块 SDK 发布目录下端到端耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
