# cockpitguard

Node.js 20+。`node cockpitguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY`，每次输出一行 JSON。基础测试为 `node --test tests/test_basic.mjs`。

## 配置

根对象含 `cockpitApps` 数组。返回 `{ok, config, removed, duplicate_intents, service_cycles}`。
- `telematicsUrl` 只收公网 HTTPS/WSS，`cardActionUrl`、`mediaPosterUrl` 只收公网 HTTPS 或单斜杠站内路径。拒绝凭据、非公网主机、混淆 IPv4、封装非公网 IPv4 的 IPv6（映射、NAT64、6to4、Teredo）、反斜杠与控制字符、任意编码层次的穿越段和伪协议相对路径。保持通过的原串。离线检查字面地址及主机名，无 DNS 查询。
- `grantedCaps` 去首尾空白、转大写、保序去重，限 NAV/MEDIA/CLIMATE/VOICE/PARKING。`signAlg` 去首尾空白转小写，限 ed25519/es256/rsa-pss-sha256。
- `busHeaders` 大小写重名的整组删除，删除非 HTTP token 名、非字符串值及名称或值含 CR/LF/NUL 的头。递归删除 `__proto__`/`constructor`/`prototype`，头内忽略大小写。`removed` 含 `addresses,capabilities,policies,keys,headers`，各按移除项计数，保留键只计 keys，合法权限的去重不计；错误容器计一项并移除。
- `voiceCardHtml`、`alertSheetHtml` 递归解码实体，删除危险子树、注释和声明，保留安全文字、常规排版及安全链接和图片。白名单标签为 a/b/br/code/div/em/h1–h6/i/img/li/ol/p/small/span/strong/u/ul；允许 class/title/aria-label、a 的 href、img 的 src/alt。链接额外允许安全局部锚点。剥离行内样式和事件。转义输出中的文本及属性。 `hudCss` 是声明列表，保留安全颜色、字体、排版及间距，识别注释和 CSS 转义变异，删除资源引用、指令和可执行值。序列化为 `属性: 值; 属性: 值`。
- 应用以 `appId` 标识，`vehicleSeries` 分组。`intentKey` 首尾去白、转小写，连续空白和连字符折为单个连字符。重复意图报告为 `{vehicleSeries,intentKey,appIds}`，仅统计不同应用。`serviceDeps` 引用同组 appId，报告所有有向简单环 `{vehicleSeries,cycle}`。含自环，首尾重复且以最小 ID 开头。各数组按键依次做字典序排序。

## 发布目录

`cockpit-app-manifest.json` 的 `subpackages` 以分片 ID 为键，条目包含必填 `entry` 与可选 `resources,requires,entrySri`。路径为目录根下的普通文件，保留字面拼写。返回 `{ok,broken_refs,sri_issues,orphan_assets,module_cycles,credential_locations}`。
- 断链和越界用 `{subpackage,path}`，去重。缺失或非法入口只报断链。`sri_issues` 用 `{subpackage,path,reason}`，区分 missing/weak_algorithm/malformed/mismatch。仅认可规范 base64、长度及内容相符的 sha256/384/512 摘要。摘要列表按最强算法校验，任一语法非法项使元数据无效。
- 递归列出未被引用的文件，排除清单、.map 和符号链接。`requires` 的环与服务环采用相同规则，直接返回环数组。忽略未知依赖。审计数组按分片、路径或环字典序排列。
- 对引用的 JS/MJS/CJS 每个文件扫一次 `/\bCAR_TOKEN_[A-Z\d]{16,}\b/g`。用最后一个 SourceMap 指令溯源，支持本地外链、base64 内联、v3 平面和嵌套索引、局部外链分区、有符号 VLQ 和跨行状态。按同行不超过目标列的最近段查找，未映射段阻断。坏行不提交增量，坏分区隔离。返回 `{file,line,column,source,source_line,source_column,confirmed}`，位置为从 1 开始的 UTF-16 坐标，按生成位置排序。映射不可用时三个原始字段为 null。只有嵌入的原文在映射坐标处含相同的完整凭据才确认。报告不回显凭据，不访问网络。
- `bench` 返回 `ok,apps,removed,duplicate_intents,service_cycles,broken_refs,sri_issues,orphan_assets,module_cycles,credentials,seconds,rss_bytes`，各明细字段为数量，removed 为计数对象。4000 条配置和 40 个分片应在 0.35 秒和 128 MiB 峰值 RSS 内完成。
