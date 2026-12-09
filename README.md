# otaguard

面向智能硬件与物联网固件 OTA 发布策略的净化器与运维台静态分包审计工具。需要 Node.js 20+，不依赖外部包。

```sh
node --test tests/test_basic.mjs
node otaguard.mjs clean examples/rollout.json
node otaguard.mjs audit examples/console-dist
node otaguard.mjs bench examples/rollout.json examples/console-dist
```

## 1. 策略净化与通道拓扑分析（`clean` / `cleanRollout`）

输入为 JSON 对象（含 `channels` 数组），递归执行净化并统计 `removed: { addresses, headers, keys, policies }`：
- **原型链键剥离**：递归删除键名为 `__proto__`、`constructor`、`prototype` 的属性并计入 `removed.keys`，净化过程不得污染对象原型。
- **端点地址校验**（`mirrorUrl`、`telemetryUrl`、`rollbackUrl`）：仅保留合法站内相对路径（以单 `/` 开头、不含 `//`、反斜杠、控制/零宽字符及任意多层 URL 编码后的 `.`/`..` 路径穿越段）或安全 `https://` 地址（禁止凭据、`localhost`、`.local`/`.internal`/`.home.arpa`、IPv4 私有/回环/链路本地/CGNAT/零网段/保留段及八进制/十六进制/整数伪装主机、IPv6 非公网/回环/ULA/链路本地/`::ffff:` 映射私有 IPv4/NAT64 `64:ff9b::/96` 映射私有 IPv4/6to4/Teredo 内网地址以及原始路径中的穿越段）。不合法字段删除并计入 `removed.addresses`。
- **签名算法策略**（`signatureAlg`）：去首尾空格并转小写，仅允许 `ed25519`、`ecdsa-p256`、`rsa-pss-sha256`；其余删除并计入 `removed.policies`。
- **设备请求头**（`deviceHeaders`）：删除保留键（计入 `removed.keys`）；按大小写不敏感检测重复头名，凡出现重名键全部剔除，同时剔除键名或键值含 `\r`/`\n`/`\0` 或非字符串值的条目，均计入 `removed.headers`。
- **升级公告与弹窗样式**：
  - `releaseNotesHtml` 与 `warningBannerHtml`：对 HTML 实体执行多轮解码至不动点（支持无分号十进制/十六进制与命名实体），剥离注释、CDATA、声明及高危标签子树（`script`、`style`、`textarea`、`title`、`xmp`、`noembed`、`noframes`、`plaintext`、`svg`、`math`、`iframe`、`frame`、`frameset`、`object`、`applet`、`form`、`button`、`select`、`template`、`noscript`、`canvas`、`audio`、`video`、`foreignobject`），仅保留安全白名单标签（`a, b, br, code, div, em, i, img, li, ol, p, small, span, strong, sub, sup, ul`）及安全属性（共享 `class, lang, title`；`img[alt,src]`；`a[href]`，`href` 仅接受安全锚点 `#[\w.-]+` 或通过端点校验的地址，`src` 须通过端点校验），丢弃全部事件属性与 `style`。
  - `bannerCss`：先剥离注释并解码 CSS 十六进制/反斜杠转义，仅保留白名单外观声明（`color, background-color, border-color, font-size, font-weight, text-align, padding, margin, border-radius, line-height, opacity`），剔除 `@import`、`expression(...)`、`url(...)`、`image-set(...)`、`behavior`、`-moz-binding` 及危险协议值。
- **按群组拓扑核查**：按 `fleet` 分组返回字典序排列的 `duplicate_builds`（规范化 `buildTag`：去首尾空白、连续空白转 `-`、折叠连续 `-`、转小写，跨通道重名时报告 `{ fleet, buildTag, channels }`）和 `rollout_cycles`（`requires` 构成的全部有向简单环，旋转为字典序最小节点开头 `[a, ..., a]` 后按 `{ fleet, cycle }` 排序）。

## 2. 运维台静态分包与 SourceMap 逆向审计（`audit` / `auditBundle`）

读取目录根部 `ota-console-manifest.json`（含 `chunks` 对象，每项可包含 `file`、`integrity`、`imports`、`assets`）：
- **断链与越界**（`broken_refs`）：`file` 或 `assets` 缺失或包含非法/越界路径时记为 `{ chunk, path }`；文件不存在时不得重复报入 `sri_issues`。
- **子资源完整性**（`sri_issues`）：仅当 `file` 存在时核验 `integrity`，仅认可字节长度准确且摘要匹配的 `sha256`/`sha384`/`sha512` 标准 base64；空缺报 `missing`，仅有 `md2`/`md5`/`sha1` 报 `weak_algorithm`，强算法哈希不匹配或错长报 `mismatch`，其余报 `malformed`。
- **孤儿资产**（`orphan_assets`）：目录中未被清单 `file`/`assets` 引用的文件，排除清单本身及 `.map` 文件，字典序排列。
- **模块依赖环**（`module_cycles`）：由 `chunks[id].imports` 构成的全部有向简单环（旋转为最小节点开头并字典序排列）。
- **凭据逆向定位**（`credential_locations`）：扫描所有清单引用的 `.js`/`.mjs`/`.cjs` 脚本中的 `OTA_SECRET_[A-Z0-9]{16,}`，以最后一个 `sourceMappingURL` 指令定位外链或内联 base64 SourceMap v3（支持多行跨行 VLQ 累加、负 VLQ、坏行隔离、分级 `sections` 与外部段环保护），映射回 1-based `{ file, line, column, source, source_line, source_column, confirmed }`，并在 `sourcesContent` 精确核对原位前缀以输出 `confirmed`。

## 3. 基准目标（`bench`）

在 4000 条固件通道配置与大型运维台分包下，端到端执行耗时不超过 0.35 秒、峰值驻留内存不超过 128 MiB。
