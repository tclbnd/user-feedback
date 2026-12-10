# 火险巡护交付接口

使用 Node.js 20 或更新版本。命令成功时在标准输出写一个 JSON 对象，失败时非零退出。

```sh
node fireguard.mjs clean CONFIG
node fireguard.mjs audit DIRECTORY
node fireguard.mjs bench CONFIG DIRECTORY
node --test tests/test_basic.mjs
```

## 巡护策略

配置对象的 `patrolPolicies` 数组保存策略。每条用 `forestZone` 和 `sectorId` 标识，`towerCode` 是瞭望塔编号，`handoffSectors` 是同林区目标分区 ID 列表。净化端点、白名单、上行头、告示与样式的规则见题面。未点名的字段照原样保留，内部对象仍需移除保留键。合法等级重复项无删除计数，非数组等级转换为空数组并记一次无效。每个保留键只记一次，删除整棵保留键子树。无效上行头对象计一次；有效对象中每个无效头各计一次。

`clean` 返回 `{ok, config, removed, duplicate_towers, patrol_cycles}`。`config` 为净化结果，`removed` 包含 `endpoints`、`grades`、`policies`、`keys`、`headers` 计数。塔号报告项为 `{forestZone, towerCode, sectorIds}`，环为 `{forestZone, sectors}`，含自环；跨林区或未知分区连接不参与。报告按林区与塔号或环序列升序，同一塔号收录不同分区 ID。使用原字符串的字典序。

## 护林端分包

目录根部的 `forestry-ui-manifest.json` 形如 `{"canopyModules":{"radio":{"bundle":"sector/radio.mjs","seal":"sha384-…","resources":[],"requires":[]}}}`。`requires` 引用其他模块 ID，虚拟模块可省略 `bundle`。`bundle` 和 `resources` 从目录根部定位普通文件，越界与符号链接均视为无效引用。审计在本地读取静态文件。端点的公网判断基于地址字面值，不发起解析或网络请求。

`audit` 返回 `{ok, broken_refs, sri_issues, loose_assets, module_cycles, fire_key_origins}`。断链为 `{module, resource}`；SRI 问题多一个 `problem`，取 `absent`（空缺）、`weak`（无支持算法但有其他算法）、`invalid`（摘要格式或长度无效）、`different`（摘要与文件不同）。多个摘要用空白分隔，取最强的受支持算法，只需同强度一个规范 Base64 摘要匹配。按模块、路径排序并去重断链。`loose_assets` 是未被引用的普通文件路径，省略根清单和映射文件。`module_cycles` 是仅含已知模块 ID 的规范闭合环数组，按节点序列排序。

`fire_key_origins` 按脚本路径、生成行列排列。其项为 `{bundle, generated_row, generated_col, original_path, original_row, original_col, confirmed}`，从 1 计数，列按 UTF-16 代码单元。映射采用同一生成行不晚于凭据起始列的最近段；无源段会中断前一段的覆盖。外链映射和外部分段按其所在文件的路径解释，内联分段沿用父映射的基准路径；绝对源标识可保留。无可用映射时原始三项是 `null`，`confirmed` 为 `false`。

`bench` 返回 `ok`、`policy_count`、`removed`、两个巡护报告和五个发布报告的条目数，以及端到端 `seconds`、峰值驻留内存字节数 `rss_bytes`。
