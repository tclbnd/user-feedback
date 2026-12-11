# deflatez

零依赖 RFC 1951 兼容标准 DEFLATE 通用无损压缩（LZ77 32 KiB 滑动窗口 + 动态/静态/非压缩三类块 + 长度受限 `<= 15` 位范式哈夫曼编码）与任意切分流式对抗解码引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./deflatez compress <in_file> <out.dfz> [level=fixed|dynamic|stored]
./deflatez decompress <in.dfz> <out_file> [chunk_spec=full|1|7|1,3,11,29]
./deflatez bench
```

## 容器与流格式规范

- **外层封装（`.dfz`）**：
  - 4 字节魔数 `"DFZ1"` + 原生 RFC 1951 DEFLATE 比特流 + 8 字节小端尾标（4 字节原始数据 IEEE 802.3 CRC32 + 4 字节原始长度 `uint32_t` 模 $2^{32}$）。
  - 其中中间负载严格遵循标准 RFC 1951 DEFLATE 规范（LSB-first 位序，支持 `BTYPE=00` 非压缩存储块及 `LEN`/`NLEN` 互补校验、`BTYPE=01` 固定哈夫曼块、`BTYPE=10` 动态哈夫曼块含码长游程码 `16/17/18`，严禁接受 `BTYPE=11`），可与标准 `zlib.decompress(raw, -15)` 完全互通！
- **流式任意切分解码（`decompress`）**：
  - 支持 `chunk_spec`：`full`（整包）、正整数 `k`（每次喂入 `k` 字节，包括 `1` 字节极限切分）或逗号分隔循环字节长序列（如 `1,3,11,29`）；
  - 任意切分粒度解码输出必须逐字节完全等价，且正确处理 `distance < length` 重叠游程回引复制；
  - 遇到魔数非法、截断比特流、`BTYPE=11`、`LEN != (~NLEN & 0xFFFF)`、超定或残缺哈夫曼表（Kraft 校验失败）、越界回引距离（超出已输出窗口长度）、非法符号（286/287/30/31）、尾标缺失或 CRC32/长度不匹配时，必须安全拦截退出码 `1` 并输出 `{"ok":false,"error":"CORRUPT"}` 且零内存越界。
- **输出协议**：
  - `compress`：`{"op":"compress","ok":true,"raw_bytes":R,"compressed_bytes":C,"ratio":RATIO,"crc32":"<8hex>"}`
  - `decompress`：`{"op":"decompress","ok":true,"raw_bytes":R,"chunks":K,"crc32":"<8hex>"}`
  - 缺失文件或参数非法退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./deflatez bench`：4 MiB（4,194,304 字节）混合结构化 JSON 日志、高重叠重复模式与不可压缩随机段负载，动态/自适应压缩并校验压缩比 `>= 3.2x`，再用 `full` 与 `1,7,23,61` 切分流式解码两次并验证与原始数据 CRC32 和逐字节完全一致，要求 `ok == true`、`raw_bytes == 4194304`、`ratio >= 3.2`、`exact_match == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
