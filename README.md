# 公积金网厅配置与发布检查

Node.js 20+，输出单行 JSON。运行 `node fundguard.mjs clean CONFIG`、`node fundguard.mjs audit DIRECTORY` 或 `node fundguard.mjs bench CONFIG DIRECTORY`。

- 配置根对象包含 `strategies`。每条策略可带 `cityCode`、`deskId`、`forwardDesks`（窗口 ID 列表）和 `applications`（每项含 `appId`、`appRefNo`）。同城编号冲突按 `{cityCode, appRefNo, applicationIds}` 报告。同城窗口环按 `{cityCode, deskCycle}` 报告。两表按城市、编号或环顺序升序，同一申请 ID 只计一次。
- `clean` 返回 `{ready, housingConfig, removed, duplicate_apps, review_cycles}`。剔除项分别计入 `removed.endpoints/reasons/policies/keys/headers`。理由重复项合并。保留键从配置和请求头剥离，重名请求头全部剔除。站内地址以单斜杠开始。拒绝非公网 IPv4、IPv6、共享地址与非规范数字主机。检查 IPv4 映射、NAT64、6to4 和 Teredo 的地址范围，拒绝 NAT64 本地前缀。
- 两个富文本字段保留简单文档标签及展示属性。链接可用允许的端点或页面锚点，图片可用允许的端点。转义文字按文本输出。卡片样式输入为声明列表，保留安全展示声明并用 `; ` 连接。
- 发布根目录的 `housing-ui-manifest.json` 含 `shards` 对象，以分片 ID 为键。可用字段为 `bundlePath`、`sri`、`resources`（资源路径数组）、`dependencies`（分片 ID 数组）。路径相对发布根目录。
- `audit` 返回 `{ready, broken_refs, sri_issues, unlisted_resources, module_cycles, fund_signature_hits}`。断链行是 `{shardId, refPath}`，摘要问题加 `diagnostic`（`missing`、`weak_algorithm`、`malformed` 或 `mismatch`）。任一合法强摘要匹配即通过。断链和摘要问题按分片、路径排序，孤儿路径与环按字典序排序。
- 被引用脚本中匹配 `/\bFUND_SIG_[A-Z\d]{16,}\b/g` 的标记逐处报告 `{bundlePath, generatedLine, generatedColumn, sourcePath, originalLine, originalColumn, confirmed}`。位置从 1 起算，列用 UTF-16 代码单元。按文件及生成位置排序。同一生成行取就近的左侧映射，原列取该映射的原始列。无法定位时三个源位置字段为 `null`。仅在 `sourcesContent` 对应坐标找到完整标记时确认。
- `bench` 返回 `ready`、`strategy_count` 条数、`removed`、两张配置报告与前四张发布报告的条数、`signature_hits`、`elapsed_seconds`、`peak_rss_bytes`。计时包含配置读取、净化和发布审计。

`node --test tests/test_basic.mjs` 可运行基础检查。示例位于 `examples/`。
