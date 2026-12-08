# rpccodec

紧凑二进制帧容器与嵌套 TLV 报文编解码器（`RPK2` 格式，C11，无第三方依赖）。

## 构建与命令
- `make`：编译发布版 `rpccodec`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `rpccodec_asan` 并运行对抗自检
- `make test`：编译并运行基础功能测试
- `make bench`：生成 24 MiB 原始载荷基准包并报告解码吞吐与峰值内存

## CLI
- `rpccodec gen <out.rpk> <frames> <seed>`：生成合法嵌套压缩基准包，输出 JSON 摘要。
- `rpccodec decode <in.rpk>`：严格校验、解压并解析全部帧与嵌套节点。
  - 合法时退出码 0，stdout 输出一行 JSON：
    `{"ok":true,"frames":F,"nodes":N,"uncompressed_bytes":B,"digest":"<16hex>","seconds":T,"max_rss":R}`
  - 非法时退出码 1，stdout 输出一行 JSON：
    `{"ok":false,"error":"<CODE>","offset":O}`
- `rpccodec bench`：执行 24 MiB 基准解码并输出含吞吐 `mb_s`、耗时 `seconds` 与峰值内存 `max_rss` 的 JSON。

## `RPK2` 容器与嵌套 TLV 规范
1. **文件头（16 字节，小端）**：`magic="RPK2"(4B)`、`version=2(u16)`、`flags=0(u16)`、`frame_count(u32)`、`header_crc32(u32)`（前 12 字节 IEEE CRC32）。文件末尾不得存在未消费字节。
2. **帧头（16 字节，小端）**：`raw_len(u32)`、`comp_len(u32)`、`codec(u8: 0=RAW, 1=LZ77)`、`pad=0(u8)`、`frame_flags=0(u16)`、`payload_crc32(u32)`（解压后荷载的 IEEE CRC32）。
   - 单帧 `raw_len` 不得超过 `4194304`（4 MiB）；全文件累计解压字节不得超过 `33554432`（32 MiB）；`codec=0` 须满足 `comp_len == raw_len`。
3. **LZ77 块格式（`codec=1`）**：
   - 控制字节 `tag < 0x80`：字面量段，长度 `L = (tag & 0x7F) + 1`（1..128），后接 `L` 字节原始数据。
   - 控制字节 `tag >= 0x80`：回溯复制段，匹配长度 `M = ((tag >> 3) & 0x0F) + 3`（3..18），紧跟 1 字节 `dist_lo`，回溯距离 `D = (((tag & 0x07) << 8) | dist_lo) + 1`（1..2048）。当 `D < M` 时必须按重叠逐字节递推拷贝。
   - 必须严格校验：`D <= out_pos`、`out_pos + M <= raw_len`，解压完成后 `out_pos == raw_len` 且压缩输入恰好消费完毕无剩余。
4. **嵌套 TLV 载荷**：每帧解压数据由一个或多个顶层节点紧密拼接组成，无尾部多余字节。
   - 节点头为 `tag_type(u8)` + 规范无符号 LEB128 变长长度 `len(u32)`（最多 5 字节，第 5 字节高 4 位必须为 0，禁止非最小冗余编码）+ `value[len]`。
   - `1 = INT64`（`len == 8`）；`2 = BYTES`；`3 = UTF8_STR`（严格 RFC 3629 UTF-8，禁过长编码、代理项 U+D800..U+DFFF 与超 U+10FFFF）；`4 = LIST`（子 TLV 序列）；`5 = MAP`（子 TLV 序列，子节点数必须为偶数，偶数位键必须为 `UTF8_STR` 且同级键不得重复）。
   - 最大嵌套深度为 `32`（顶层节点深度为 1）。
5. **摘要口径**：以 FNV-1a 64-bit（初始 `0xcbf29ce484222325`，素数 `0x100000001b3`）按解析顺序喂入每帧标记 `0xF1`+帧序号(u32 LE)，以及每个节点的 `tag_type(u8)`、`depth(u8)`、`len(u32 LE)` 和叶节点（`INT64`/`BYTES`/`UTF8_STR`）的原始值字节。

## 指标要求
- 正常包摘要与嵌套语义严格准确，全部畸形包优雅返回退出码 1 与 JSON 错误且无崩溃；
- 24 MiB 基准解码吞吐 `>= 60 MB/s`、峰值驻留内存 `<= 18 MiB`；
- `make asan` 下运行正常与对抗样本零内存错误、零未定义行为。
