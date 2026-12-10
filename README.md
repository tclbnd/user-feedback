# tsgorilla

高频时间序列 Gorilla 位流压缩（二阶差分时间戳 + IEEE-754 双精度浮点 XOR 变长位编码）、CRC32 畸形块对抗隔离与对齐窗口降采样查询引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./tsgorilla encode <in.txt> <out.tsg>
./tsgorilla query <in.tsg> <series_id> <t_start> <t_end>
./tsgorilla rollup <in.tsg> <series_id> <t_start> <t_end> <step>
./tsgorilla inspect <in.tsg>
./tsgorilla bench
```

## 编码格式与语义

- **块容器格式**：每个块以 40 字节小端块头起始，紧接 `payload_bytes` 字节位流载荷：
  - `magic[4] = "TSG1"`、`version(u16)=1`、`flags(u16)=0`、`series_id(u32)`、`count(u32)`、`min_ts(i64)`、`max_ts(i64)`、`payload_bytes(u32)`、`crc32(u32)`（覆盖除 `crc32` 字段外的块头 36 字节与完整载荷）。
- **压缩算法（Gorilla）**：
  - 时间戳采用二阶差分（Delta-of-Delta）变长比特编码（`0` / `10`+7b / `110`+9b / `1110`+12b / `1111`+64b）；
  - 双精度浮点按 IEEE-754 原始 64 位比特做 XOR 编码（复用有效窗口或 5 位钳位前导零 + 6 位有效长度减一 + 有效位载荷），确保包含 `-0.0`、次正规数及任意有限值逐比特 100% 无损还原；
  - 单个块内采样点时间戳严格单调递增，单块上限 1024 点自动切块。
- **输入文本格式（`encode`）**：每行 `<series_id> <timestamp_i64> <value_hex_or_double>`（忽略空行与 `#` 注释；以 `0x` 开头按 16 位十六进制原始 IEEE-754 位模式解析，否则按有限双精度浮点解析；拒绝 `NaN`/`Inf` 或同序列非递增时间戳）。
- **查询与降采样**：
  - `query`：返回 `series_id` 在 `[t_start, t_end]` 内的全部采样点与 64 位 FNV-1a 位级哈希、跳过块数 `blocks_skipped`、完好块数 `valid_blocks` 与损坏块数 `corrupt_blocks`；
  - `rollup`：按 `bucket_idx = (ts - t_start) / step` 对 `[t_start, t_end]`（`step >= 1`）做对齐降采样，输出每个非空桶 `[bucket_ts, count, min, max, sum]`；
  - `inspect`：扫描容器全部块，输出 `valid_blocks`、`corrupt_blocks`、`total_points`、`file_bytes`、`compression_ratio`（严禁对截断、坏魔数、越界长度或 CRC32 损坏文件崩溃；若文件完全无任何有效块且含损坏块则输出 `{"ok":false,"error":"CORRUPT",...}` 并返回退出码 `1`，若部分块完好部分损坏则在 `corrupt_blocks > 0` 下安全隔离坏块并返回其余完好块结果）。

非法输入、缺失文件或语法错误退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./tsgorilla bench`：20 条序列 × 50,000 点 = 1,000,000 采样点高频混合负载，全量编码压缩、全量逐比特解码校验与 50 次时间窗口降采样，要求 `ok == true`、`points == 1000000`、`bit_exact == true`、`compression_ratio >= 4.5`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
