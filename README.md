# survstat

Python 3 和 C11 带权生存分析工具。运行 `make` 构建共享库，`make test` 运行单测，`make asan` 运行原生诊断，`make clean` 清理产物。

## 输入

文件没有文件头，每条记录占 24 字节，小端顺序为 `double time, int32 event, int32 group, double weight`。时间和权重须有限，权重严格为正，组号可用任意有符号 32 位整数。`event` 为 1 表示终止事件，为 0 表示右删失。文件至少有一条记录。核算按时刻聚合：同一时刻的全部终止事件先按风险集汇总，再统一移除该时刻的事件与删失记录；该时刻的曲线读数包含该时刻的事件。所有权重在核算前乘以 `rows / sum(weight)`，使归一化权重总和等于原始记录条数；因此把每条记录权重同时乘以同一正数不会改变曲线、标准误、RMST 或组间比较。

## CLI

```text
python3 -B survstat.py gen data.bin --rows 400000 --seed 73 --groups 4
python3 -B survstat.py audit spec.json
python3 -B survstat.py bench --rows 400000
```

审计配置形如 `{"path":"data.bin","times":[0,1,12],"tau":12,"origin":0,"shards":1}`。路径相对配置文件，查询时刻可乱序、重复或为空。积分区间由 `origin` 与 `tau` 指定，起点默认零，终点不得早于起点。到最后观测之后沿用最后读数。分片数为正整数，默认一，超过记录数按记录数接受；分片只是输入配置，原生核算始终在同一条全局排序、同刻聚合的时间轴上完成，因此两片、八片、六十四片或超过记录数的分片得到完全相同的汇总结果。组数和查询点数没有 4 组/16 点的人为上限，仅受可用内存和数值范围限制。批量配置使用 `{"name":"report","tasks":[...]}`。

## JSON

单任务成功时有 `ok`、`rows`、`times`、`tau`、`origin`、`groups`、`logrank`。组条目按组号升序，含 `group`、与查询位置一一对应的 `survival`、`log_survival`、`stderr`，以及积分区间的 `rmst`。确定归零时对数读数为 `null`。组间比较给出 `chi2` 和有效自由度 `df`，无可比较信息时两者为零。标准误和组间比较均以全部权重归一到原始记录条数为口径。

单任务失败时输出 `ok=false` 和 `error_code`，包括 `ERR_SPEC`、`ERR_DATA`、`ERR_RESOURCE`。批量输出保留 `name` 和 `tasks`，有失败任务时退出状态为 1，整份 JSON 无法读取时退出状态为 2。`bench` 报告完成一次全套分析的 `seconds` 和 `rss_mib`，数据生成在计时前；40 万条样本、4 个组和 16 个查询点的本机回归目标为完整审计低于 0.18 秒、峰值常驻内存低于 36 MiB。
