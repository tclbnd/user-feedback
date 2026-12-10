# 危化品车辆通行巡检

Node.js 20+，无外部服务。入口 `node hazguard.mjs` 接受 `clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY`，成功输出一个 JSON。

- 配置根对象含 `gatePermits`。通行证由 `parkId` 和 `permitId` 标识，`nextGates` 引用同园区编号。结果 `gateConfig` 返回处理后的完整配置，`removed` 对被剔除的 `endpoints/groups/policies/headers/keys` 分别计数。合法货类 `GAS_PRESSURE/ACID/SOLVENT/OXIDIZER/TOXIC`，押运档 `gps-only/beacon-escort/night-ban`。去掉首尾空白，转换大小写，合法货类重复不计剔除。请求头重名的每个条目都剔除，原型保留键计入 `keys`。
- `duplicate_plates` 为 `{parkId,permitPlate,permitIds}`，车牌规范化后按园区和车牌排序。`corridor_cycles` 为 `{parkId,corridor}`，按园区和环排序，含自环。
- 发布目录根清单 `park-gate-manifest.json` 的 `gateBundles` 以分片编号为键，值含 `entryPath`、`entrySri`、`resourcePaths`、`requiresBundles`。结果含 `bundle_count`、`broken_refs: [{bundleId,requestedPath}]`、`sri_issues: [{bundleId,entryPath,reason}]`、`orphan_files`、`module_cycles`。同一最强算法有一条匹配即通过，摘要必须符合标准 Base64 和算法字节长度。原因取 `missing/weak_algorithm/malformed/mismatch`。
- `haz_auth_sites` 逐处报告 `generated_file/generated_line/generated_column/original_source/original_line/original_column/confirmed`。凭据模式 `/\bHAZ_AUTH_[A-Z\d]{16,}\b/g`。坐标使用 1 起始的 UTF-16 列；原坐标取同生成行最近的左侧映射锚点，缺映射为 null。原始内容在该列有同一完整凭据时置 `confirmed`。相对源路径以映射所在目录和源根合并，归入发布目录相对坐标。
- `bench` 跑完净化和审计，输出 `permit_count/bundle_count/elapsed_ms/peak_rss_mib`。峰值为进程驻留内存。样例见 `examples/`，基础测试运行 `node --test`。

## 园区约定

`fenceAlarmUrl` 只接受公网 HTTPS，`loadingGuideUrl`、`routeMapUrl` 也接受安全的站内相对地址。站内地址以单斜杠开头。公网检查基于地址本身，需拒绝内嵌身份、非公网网段、非常规 IPv4 拼法和 IPv6 转换或隧道段。路径的多层百分号编码也需判定，安全地址保留原始大小写。原型保留键为 `__proto__`、`constructor`、`prototype`。车牌查重依次去首尾空白、将连续空白转成短横线、折叠连续短横线并转大写。

`loadingNoteHtml` 与 `emergencyTipHtml` 保留展示所需的结构、文本、标题、图注和安全链接，危险子树整体清除。对 `gateBannerCss` 保留安全样式声明，按净化后的样式语义判断转义和注释中的内容。

断链路径以清单原值报告，同一分片内同一路径只报一次。不存在的入口只计断链。孤儿清单排除映射文件与根清单。源码审计覆盖外链与含字符集声明的内联 Base64 映射，分级子映射可外链或内嵌，外链相对所在映射位置解析。坏行只影响该行，后续行沿用最后一个有效状态。空映射段阻断前一锚点。

基准为 4000 条通行策略与 40 个分片目录，净化加审计不超过 350 毫秒，峰值不超过 128 MiB。
