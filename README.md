# 气象预警发布门禁

Node.js 22+，无需安装依赖。运行 `node wxguard.mjs clean CONFIG`、`node wxguard.mjs audit DIRECTORY` 或 `node wxguard.mjs bench CONFIG DIRECTORY`。输出 JSON，输入保持原状。基础测试用 `node --test`。

## 发布策略

输入对象的 `alertPolicies` 包含发布策略。输出 `weather_config` 保留原结构，`removed` 含以下计数。

- `endpoints` 计无效端点。CAP 回调 `capFeedWebhookUrl` 只收公网 HTTPS，雷达 `radarOverlayUrl` 和避险地图 `shelterMapUrl` 另可用站内相对路径。地址校验覆盖原始及多层解码后的穿越段、协议相对地址、凭据、控制字符、私有域和非公网 IP，以及非标准 IPv4 和映射地址。保留合规地址原文。域名判断基于字面值，命令全程离线。
- `signals` 计非法信号项。`signalColors` 去首尾空白转大写，仅收 BLUE、YELLOW、ORANGE、RED、ADVISORY。有效项保序去重。
- `policies` 计不合规的 `hazardKind` 字段。去首尾空白转小写后仅收 typhoon、rainstorm、blizzard。删除无效字段。
- `keys` 计所有层级的 `__proto__`、`constructor`、`prototype`。`headers` 计 `broadcastHeaders` 中大小写重名的每条头、非字符串值和键值含 CR/LF/NUL 的条目。保留键仅计入 `keys`。
- `defenseGuideHtml` 与 `bulletinNoteHtml` 保留常用排版、类名、标题、尺寸和通过校验的链接及插图。剥离危险子树、事件属性、行内样式等。多轮解码后仍保持合法转义文本。`alertRibbonCss` 支持声明列表及普通选择器规则。识别注释和十六进制转义，保留安全的外观声明，去掉外部加载、危险函数与不支持的规则。

`duplicate_bulletins` 返回 `{bureauCode, bulletinIds}`。去首尾空白，连续空白改为连字符，折叠连字符后转大写。仅返回重复号，按台站、编号排序。`cascade_cycles` 合并同一 `bureauCode` 的 `forwardBureaus` 边并输出全部有向简单环，含自环。每条以字典序最小节点起止，环列表按字典序排列。

## 发布包

根目录 `weather-pub-manifest.json` 的 `bulletinShards` 按分片编码索引。每项包含 `entryScript`、`digests`，可选 `supportFiles` 和 `loadsShards`。路径使用正斜杠。审计递归遍历普通文件。

- `broken_refs` 含 `{shardCode, path}`，记录每个分片的缺失或越界引用；没有有效路径值时用 null。缺件只报断链。
- `sri_issues` 含 `{shardCode, path, reason}`。对存在的入口校验 SHA-256/384/512，摘要按空白分隔，验证标准 Base64 和摘要字节长度。同最强算法的任一正确摘要可通过。原因取 `missing`、`weak_algorithm`、`malformed`、`mismatch`。
- `orphan_assets` 列出未引用文件，映射文件和清单除外。`module_cycles` 对分片依赖使用同样的环规则。
- `signing_exposures` 按文件和位置报告 `/\bWX_SIG_[A-Z\d]{16,}\b/g` 的命中，每项含 `file, line, column, source, source_line, source_column, confirmed`。行列从 1 起，列按 UTF-16 计。支持末条映射注解指向的本地外链或含 charset 的内联 base64、跨行与负 VLQ、嵌套分级偏移和外链段。以内联段归属文件或外链段自身目录解析 `sourceRoot`。在同一生成行查覆盖该点的映射锚点，坏行隔离；无定位时源码三列用 null；只有 `sourcesContent` 的映射位置含同一个完整凭据时才确认。

`bench` 合计报告 `ok, policy_count, removed, totals, seconds, rss_bytes`。输入规模 4000 条策略、40 个分片。计时包括读取、净化与审计，限 0.35 秒，峰值 RSS 限 128 MiB。
