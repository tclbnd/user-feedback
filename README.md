# repoguard

Node.js 20+，无依赖。node repoguard.mjs clean CONFIG、audit DIRECTORY 或 bench CONFIG DIRECTORY 输出单个 JSON。报告有发现时仍退出 0，输入无效时报错。

## 目录配置

输入对象包含 datasets 数组。clean 返回 ok、catalog、removed、duplicate_dois、citation_cycles。

- harvestUrl 要求绝对公网 HTTPS。landingUrl、downloadUrl 还允许单 / 开头的站内路径。拒绝凭据、内网主机、非公网 IP、非规范 IPv4、私有隧道地址，以及控制字符、反斜线和多层编码穿越。路径校验排除查询和片段。删除计 urls。
- licenseIds 去首尾空白并大写，保序去重。允许 MIT、APACHE-2.0、CC-BY-4.0、CC0-1.0、BSD-3-CLAUSE。非法项计 licenses，非数组计一次并返回空数组。
- checksumAlg 去首尾空白并小写。允许 sha256、sha384、sha512、blake2b。删除计 policies。
- 递归删掉 __proto__、constructor、prototype，删除计 keys。mirrorHeaders 只留 HTTP token 头名与字符串值。剔除重名或含 CR、LF、NUL 的项，计 headers。头名忽略大小写，保留键优先计 keys。
- abstractHtml、citationHtml 保留常见排版、class/title/lang/dir、图片 alt 与安全 src、链接安全 href 与锚点。删除注释、声明、活动标签树。portalCss 保留安全排版、尺寸、边框和颜色声明。实体、注释、转义变体同样净化。
- 引用图按 consortium 隔离。cites 先匹配 recordKey，再按规范化 DOI 匹配组内记录。重复 DOI 报 {consortium, doi, records}，DOI 去首尾空白、去 doi: 或 DOI 解析器前缀并转小写。环报 {consortium, loop}，含自环，首尾相同，从最小节点开始。报告与 records 按字典序排。

## 门户发布包

根目录的 repo-portal-manifest.json 包含 shards 对象。键为分片名，值含 entry、可选 resources 数组、digest 和可选 dependsOn 分片名数组。路径为包根相对，忽略符号链接。缺失或越界引用进 broken_refs，形如 {shard, resource}。仅对存在的入口验证强 SRI。sri_issues 增加 problem（missing、weak_algorithm、malformed、mismatch）。接受规范标准 Base64 的 SHA-256/384/512，使用最强算法组。孤儿路径进 orphan_files，排除清单与 .map。module_cycles 为规范化环数组。

token_origins 扫描引用的脚本及样式里的 REPO_TOKEN_ 凭据，后缀至少 16 位大写字母或数字。最后一个 SourceMap v3 声明生效。支持包内外链、内联 JSON Base64、嵌套偏移及有符号跨行 VLQ。隔离坏行和坏分区。每条报告含 bundle、generated_line、generated_column、original_source、original_line、original_column、confirmed。1 起算，列用 UTF-16，取同行最近且不超过命中列的段。无映射填 null。sourcesContent 原位匹配才确认。按文件、行、列排。

bench 输出 dataset_count、shard_count、removed 及各报告条数，elapsed_seconds 为端到端秒数，peak_rss_bytes 为进程峰值 RSS。4000 条及 40 分片限 0.35 秒、128 MiB。

基础测试用 node --test tests/test_basic.mjs 执行。
