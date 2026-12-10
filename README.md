# ranscodec

多上下文（Order-0 / Order-1）分块无损 rANS 熵编码与解码引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./ranscodec run <case.txt>
./ranscodec bench
./ranscodec selftest
```

`make test` runs the CLI integration test and the broader payload/quality/corruption suite in `tests/test_engine.py`. `make asan` builds with AddressSanitizer + UndefinedBehaviorSanitizer, runs `tests/test_asan.py`, and runs the same engine suite against `ranscodec_asan`. `ranscodec selftest` performs in-process round trips for empty, constant, skewed, random, strongly correlated and all-symbol payloads plus thousands of truncated/flipped/mutated stream checks.

## 码流容器与编码规范

归档容器采用小端字节序：8 字节魔数 `RNSC01\0\0` + `uint32_t num_blocks`，后接 `num_blocks` 个独立块。每个块包含 13 字节块头（`uint8_t mode`、`uint32_t raw_len`、`uint32_t payload_len`、`uint32_t crc32`）与 `payload_len` 字节块体：

- `mode = 0 (RAW)`：直通原始字节（空块与不可压缩块防膨胀回退）；
- `mode = 1 (CONST)`：全单一字节常量块（1 字节重复值）；
- `mode = 2 (RANS_O0)`：12-bit 归一化频率表（`M = 4096`，每个出现符号频次 `>= 1` 且总和精确等于 `4096`）+ 32-bit 状态字节重整 rANS（`RANS_L = 1 << 23`）；
- `mode = 3 (RANS_O1)`：16 桶前序字节条件上下文（`ctx = (i == 0 ? 0 : (prev & 0x0F))`）共享一条 32-bit rANS 状态流，每个活跃上下文独立使用 12-bit 归一化频率表（`M = 4096`，每个出现符号频次 `>= 1` 且和精确为 `4096`）。O1 块体序列化格式为：`uint8_t active_context_count`，随后按上下文号升序排列每个活跃上下文：`uint8_t context_id`、`uint16_t active_symbol_count`、每组 `uint8_t symbol + uint16_t freq`；表后为 `uint32_t` 初始 rANS 状态，最后是与 O0 相同约定的重整字节。

解压缩必须严格校验文件魔数、长度边界、块模式、频率表合法性（无重复符号、每项频次 `>= 1`、总和精确为 `4096`）、rANS 状态区间下界与字节消耗完备性（解码满 `raw_len` 后必须恰好耗尽块体并回到 `RANS_L`），以及还原后的 IEEE 802.3 CRC32；任何截断、篡改或畸形码流均须安全拒收且零内存越界。当前实现只接受编码参数范围内的块长（`raw_len <= 1 MiB`），并对单次归档累计解码量设置 256 MiB 上限以阻止畸形压缩炸弹。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `ENCODE <in_path> <out_path> [AUTO|O0|O1|RAW] [block_size]`：分块编码文件（默认 `AUTO`、`block_size = 65536`，范围 `[256, 1048576]`），输出单行 JSON `{"op":"encode","ok":true,"raw_bytes":N,"encoded_bytes":E,"ratio":R,"blocks":B,"crc32":"..."}`。
- `DECODE <in_path> <out_path>`：解码并校验文件，成功输出 `{"op":"decode","ok":true,"raw_bytes":N,"crc32":"..."}`；若输入为截断或损坏码流，安全拒收并输出 `{"op":"decode","ok":false,"error":"CORRUPT"}`（不写坏输出）。

脚本指令或参数非法时退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- 高偏态与强前序关联分块压缩率逼近香农熵上界（高偏态段不超过理论熵 + 3%，强关联段 Order-1 显著优于 Order-0）；全单字节块极小输出；不可压缩随机块不膨胀（ratio `<= 1.005`）；
- `./ranscodec bench`（16 MiB 混合分布编码 + 解码 + 坏包拦截压测）须达成 `ok == true`、`roundtrip_exact == true`、`corrupt_rejected == true`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
