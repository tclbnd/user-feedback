# tsgorilla

C++17 遥测时间序列存储。构建需要支持 POSIX 文件同步的系统与 Python 3。
运行 `make all`、`make test` 或 `make asan`。使用 `make clean` 清理构建产物。

## 命令

`./tsgorilla script <db_dir> <ops.txt>` 从文本脚本逐行执行。
空行与以 # 开头的整行注释跳过。名称为最长 1024 字节的非空 UTF-8 单词。
时间戳为有符号 64 位毫秒整数。值接受十进制与十六进制有限 binary64。
拒绝 NaN、无穷与非法参数，出错时返回非零并在标准错误指明所在行。

| 命令 | 行为 |
| --- | --- |
| `APPEND sid ts val` | 加入活跃数据，允许乱序，同一序列同一时戳以最后一次写入为准 |
| `FLUSH` | 将新增块同步到磁盘，写入完成后才返回 |
| `COMPACT` | 将全部可见点持久化，按序列及时间重整为互不重叠的紧凑块 |
| `QUERY sid lo hi` | 读取 `[lo, hi)` 有序的唯一时戳点，`hi` 可用 `*` 表示无上界 |
| `DOWNSAMPLE sid lo hi bucket_ms` | 读取同一区间，以 lo 为原点按正整数毫秒划桶 |
| `SNAP_OPEN snap` / `SNAP_CLOSE snap` | 固定全部序列当前视图或关闭命名视图 |
| `SNAP_DOWNSAMPLE snap sid lo hi bucket_ms` | 读取快照中的桶，含创建快照时尚未刷盘的数据 |
| `CRASH_TRUNC_TAIL n` | 截去文件最后 n 个字节并恢复，n 至少为零且超过长度时截为空文件 |
| `CRASH_CORRUPT_LAST_CHUNK` | 翻转已刷尾块校验位并恢复，空库可重复执行 |
| `STATS` | 返回当前可见点数和已落盘空间信息 |

快照隔离随后发生的写入、刷盘和重整。退出或模拟崩溃会丢弃未持久化写入和快照。
恢复保存完整可验证的文件前缀，截净从第一个坏块开始的尾部。单进程独占数据库目录。

## Output

只为查询、降采样和统计输出 JSON Lines，每条命令一行。
查询含 `op="query"`、`sid`、`count`、`points=[[ts,val],…]` 和 `digest`。
摘要为 64 位 FNV-1a 的 16 位小写十六进制，每点依次喂入时戳和值的各 8 字节小端位样。
降采样含 `op="downsample"` 或 `op="snap_downsample"`、`sid`、`buckets` 及适用时的 `snap`。
桶字段为 `bucket_start`、`count`、`min`、`max`、`sum`、`avg`，只输出有数据的桶并按起点排序。
桶宽为正 uint64。零的最小值优先为负零，最大值优先为正零。溢出的聚合结果以 JSON null 表示。
总量和均值使用 Neumaier 补偿累加。有限读数应在落盘和重开后保持全部 binary64 位。
统计字段为 `op="stats"`、`total_points`、`blocks`、`raw_bytes`、`disk_bytes`、`bits_per_sample`、`series_count`。
原始字节按当前可见点数乘 16，落盘字节以数据文件长度计，空视图每点位数为零。

## Layout

`series.tsb` 为连续的 TSG1 块，每块最多 4096 个严格递增点，过大时间差在新块重新起始。
活跃批次达到点数上限后封成待刷块，待刷块与活跃批次都在下一次持久化之前留在内存。
块头为魔数、总长度 u32、序列名字节数 u16、点数 u16、起止时戳 i64 及 IEEE CRC32 u32。
头部整数小端。CRC 覆盖前 28 个头部字节及其后的名字与负载，跳过 CRC 字段本身。
紧跟块头的是 UTF-8 名字与 MSB 优先负载，以零补齐到字节边界。
首点为原始 64 位时戳和 64 位值。其后每点先写时戳增量再写值差。
首个增量为 ZigZag varint。其余增量差前缀为 0、10、110、1110、1111，对应 0、7、9、12、64 位负载。
短档 7/9/12 位的正半界包含在档内，超过正半界的负载再按宽度回绕。
值差为 binary64 XOR。零用 0，复用前窗用 10，新窗用 11 加 5 位前导零数与 6 位有效长度减一。
新窗前导零数上限 31，有效位跟在窗标记后。窗口在每块重新起始。

## Benchmark

`./tsgorilla bench <empty_db_dir>` 运行四个写入线程和两个并发快照降采样线程。
各写入线程写一个有抖动和量化变化的传感器序列，合计 400000 点，含 15% 延后回填。
传感器依次命名为 sensor-0 到 sensor-3。每序列的编号 i 从零开始，r 为 i 模 256，时戳为 1700000000000 加 1000i、min(r,256-r) 和每逢 173 点的 2 毫秒扰动。
传感器编号为 s 时，q 为 (i 整除 4 加 71s) 模 512，值为 18 加 4s，再加 (min(q,512-q) 加每逢 127 点的单位扰动) 除以 256。
计时包含周期刷新与重整、最终持久化及全量重启比对。摘要按序列名和时戳排序计算。
输出 JSON 含 `ok`、`samples`、`seconds`、`throughput_sps`、`bits_per_sample`、`raw_bytes`、`disk_bytes`、`digest` 和 `snapshot_reads`。
目标为每点至多 28 位、耗时至多 0.75 秒及外部实测峰值 RSS 至多 64 MiB。
