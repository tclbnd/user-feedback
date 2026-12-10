# hashjoin

严格受工作内存预算限制的多键外部哈希连接执行引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./hashjoin run <case.txt>
./hashjoin bench
```

## 表文件格式（`HJTB01\0\0`）

小端二进制格式：16 字节文件头依次为 8 字节魔数 `HJTB01\0\0`、`uint32_t num_rows`、`uint32_t num_keys`（`1` 或 `2`）；后接 `num_rows` 条 32 字节定长记录：
- `int64_t row_id`
- `int64_t key0`
- `int64_t key1`
- `uint32_t null_mask`（bit 0 表示 `key0` 为 `NULL`，bit 1 表示 `key1` 为 `NULL`）
- `int32_t payload`

## 连接语义与抗倾斜受限内存规则

- 支持六种多键等值连接：`INNER`、`LEFT`、`RIGHT`、`FULL`、`SEMI`、`ANTI`。
- **SQL 三值空值语义**：若一条记录的任意参与连接键置有 `NULL` 位，则该记录不与另一侧任何记录匹配（`NULL != NULL`）。`LEFT`/`FULL` 保留左表未匹配及含空键行（右侧输出 `right_id = -1, right_payload = 0`）；`RIGHT`/`FULL` 保留右表未匹配及含空键行（左侧输出 `left_id = -1, left_payload = 0`）；`SEMI` 仅对存在至少一个右表匹配的非空左行输出一次（右侧 `-1, 0`）；`ANTI` 对所有无右表匹配的左行（含左空键行）输出一次（右侧 `-1, 0`）。
- **外部溢出与抗倾斜保护**：当左表超过 `mem_budget_bytes` 时必须按哈希分区落盘至临时目录并逐分区处理（清理所有临时文件）；若因重度热点倾斜导致单分区二次重散列后仍超预算，必须自动切换为有界分块嵌套回退（Chunked Block-Nested），绝不无限递归或超内存崩溃。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：
- `JOIN <INNER|LEFT|RIGHT|FULL|SEMI|ANTI> <left.bin> <right.bin> <mem_budget_bytes> [bloom_0_or_1]`：执行连接并输出单行 JSON，包含 `ok`、`join_type`、`total_rows`、`matched_rows`、`left_unmatched`、`right_unmatched`、`spilled_partitions`、`skew_fallbacks`、`sum_hash`（16 位十六进制顺序无关 64 位和摘要）、`xor_hash`（16 位十六进制异或摘要）；当 `total_rows <= 64` 时同时输出按 `(left_id, right_id)` 升序排列的 `rows`（元素为 `[left_id, right_id, left_payload, right_payload]`）。
- 单行输出记录的 64 位行哈希为：`mix64(uint64(left_id) ^ 0x9e3779b97f4a7c15ULL) ^ mix64(uint64(right_id) * 0xbf58476d1ce4e5b9ULL + 0x517cc1b727220a95ULL) ^ mix64((uint64(uint32(left_payload)) << 32) | uint64(uint32(right_payload)))`，其中 `mix64(z)` 为 SplitMix64 终混函数：`z ^= z >> 30; z *= 0xbf58476d1ce4e5b9ULL; z ^= z >> 27; z *= 0x94d049bb133111ebULL; z ^= z >> 31;`。

输入非法时退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./hashjoin bench`（共 350,000 行含重度热点倾斜与空值，在 `16 MiB` 内存预算下完成外部溢出与抗倾斜校验）须达成 `ok == true`、`seconds <= 0.70`、峰值 RSS `<= 40 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
