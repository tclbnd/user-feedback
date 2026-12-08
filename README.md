# colframe

面向二进制列存帧格式 `CFR1` 的 C11 编解码工具，无第三方依赖。

## 构建与本地命令
- `make`：编译发布二进制 `colframe`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `colframe_asan`
- `make test`：运行随附测试（基础往返、错误码覆盖、畸形帧模糊、编解码往返一致性）
- `make bench`：对 16 MiB 合法混合列存帧执行解包，报告吞吐与峰值内存

## CLI
- `colframe encode <in.tsv> <out.cfr>`：首行声明列类型与编码（`int:plain`、`int:rle`、`int:delta`、`str:dict`），后续每行以 `\t` 分隔，空值写作 `\N`。
- `colframe decode <in.cfr> [--dump <out.tsv>]`：校验并解包，向 stdout 输出一行 JSON `{"rows":N,"cols":C,"nulls":K,"checksum":"hex"}`（`checksum` 为 64 位 FNV-1a 摘要：按列优先逐行喂入，空值喂字节 `0x00`，非空整数喂 `0x01` + 小端 `i64`，非空字符串喂 `0x02` + 小端 `u32` 长度 + UTF-8 字节）。
- `colframe bench <size_mb>`：生成并解包指定体积合法帧，输出吞吐 JSON。
- 失败时退出码为 `1`，输出 `{"error":"CODE"}`。

## CFR1 二进制规范（小端）
1. 帧头 20 字节：魔数 `CFR1`、version(`u8`,须为 1)、flags(`u8`,bit0 启用帧尾 IEEE CRC32，其余位须为 0)、col_count(`u16`,1–64)、row_count(`u32`,0–2000000)、uncompressed_hint(`u32`,≤67108864)、payload_len(`u32`)。帧总长须严格等于 `20 + payload_len + (flags&1 ? 4 : 0)`。
2. 随后紧邻 `col_count` 个列块。列头 7 字节：col_type(`u8`,0=INT64,1=STRING_DICT)、codec(`u8`,0=PLAIN,1=RLE_BITPACK,2=DELTA_ZIGZAG,3=DICT_RLE)、has_nulls(`u8`,0/1)、block_len(`u32`)。列体须恰好消耗 `block_len` 字节，全部列块须恰好耗尽 `payload_len`。
3. `has_nulls=1` 时先读 `ceil(row_count/8)` 字节位图（bit=1 为非空，末字节多余高位须为 0），设非空数为 `nn`。
4. 编码体（仅含 `nn` 项）：
   - `PLAIN`(0)：`nn*8` 字节小端 `i64`。
   - `RLE_BITPACK`(1)：`bw(u8,0..64)` + `base(i64)` + 若干段（ULEB128 头，最多 5 字节）：bit0=0 为 RLE（`cnt=h>>1 >= 1`，接 `ceil(bw/8)` 字节小端无符号 delta，高位须为 0，值按 u64 加 `base`）；bit0=1 为 Bit-Packed（`g=h>>1 >= 1` 组每组 8 项，占 `g*bw` 字节，超出剩余 `nn` 的尾部填充位须为 0）。
   - `DELTA_ZIGZAG`(2)：`nn` 个 ZigZag-ULEB128（每数 ≤10 字节且第 10 字节 ≤1），首项为初值，后续为 u64 累加差分。
   - `DICT_RLE`(3)：ULEB128 `dict_sz`(0..65536) + 字典条（ULEB128 长度 ≤65536 + 合法 UTF-8，字典总字节 ≤16777216），后接 `bw(u8,0..16)` 与同上 RLE/Bit-Packed 索引流（每索引 `< dict_sz`）。
5. 所有非空逻辑总展开字节不得超过 64 MiB。

## 错误码与指标
错误码：`BAD_ARGS`、`BAD_MAGIC`、`BAD_VERSION`、`BAD_FLAGS`、`BAD_CRC`、`TRUNCATED`、`TRAILING_BYTES`、`BAD_LIMIT`、`BAD_CODEC`、`BAD_BITMAP`、`BAD_VARINT`、`BAD_BITWIDTH`、`BAD_DICT_INDEX`、`BAD_UTF8`、`BAD_STREAM`。
16 MiB 合法帧解包吞吐 ≥ 35 MB/s、峰值 RSS ≤ 36 MiB；`colframe_asan` 对所有合法与畸形帧零报错。
