# bwtblock — 零依赖线性分块排序压缩（BWT+MTF+RLE0+熵编码）与抗篡改校验引擎

## 概览

`bwtblock` 是纯 C++17 实现的零外部依赖分块排序无损压缩工具，采用线性/近线性防退化块排序变换（Burrows-Wheeler Transform）、Move-To-Front（MTF）、双射二进制零游程编码（RUNA/RUNB）与自适应范围编码，并采用带独立分块 CRC32 校验和的 `.bwtz` 容器格式。

## 构建与运行

```bash
make all
./bwtblock compress <in.bin> <out.bwtz> [block_size]
./bwtblock decompress <in.bwtz> <out.bin>
./bwtblock verify <in.bwtz>
./bwtblock bench
make test
make asan
```

## 容器格式（`.bwtz`）

所有整数字段均为小端序（Little-Endian）：

1. **文件头（20 字节）**：
   - `magic`（4B）：ASCII `"BWT1"`；
   - `block_size`（4B `uint32_t`）：分块上限（合法范围 `[1024, 1048576]`，默认 `262144`）；
   - `raw_total_size`（8B `uint64_t`）：原始文件总字节数；
   - `num_blocks`（4B `uint32_t`）：压缩块数量（空文件为 `0`，非空文件须与分块数一致）。
2. **每个数据块**：
   - `raw_len`（4B `uint32_t`）：该块原始字节数（`1 <= raw_len <= block_size`）；
   - `comp_len`（4B `uint32_t`）：压缩载荷字节数；
   - `primary_index`（4B `uint32_t`）：BWT 起始行下标（须满足 `primary_index < raw_len`，或若采用原始透传块标志见下）；
   - `flags`（1B `uint8_t`）：`0` 表示 BWT+MTF+RLE0+范围编码压缩块，`1` 表示不可压缩原始透传块（此时 `comp_len == raw_len` 且 `primary_index == 0`）；其他值视为损坏；
   - `block_crc32`（4B `uint32_t`）：该块原始未压缩字节的 IEEE 802.3 CRC32；
   - `payload`（`comp_len` 字节）。

## 命令行协议

1. `./bwtblock compress <in.bin> <out.bwtz> [block_size]`：
   - `block_size` 可选，默认 `262144`，允许范围 `1024..1048576`；越界或非法参数退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`；
   - 成功退出码 `0`，输出单行 JSON：
     `{"op":"compress","ok":true,"raw_bytes":R,"compressed_bytes":C,"blocks":B,"ratio":...,"crc32":"<8位小写十六进制>"}`。
2. `./bwtblock decompress <in.bwtz> <out.bin>`：
   - 完整解码所有块并逐块校验 `block_crc32`、`raw_len` 累加和等于 `raw_total_size`、且文件末尾无多余冗余字节；
   - 成功退出码 `0`，输出：
     `{"op":"decompress","ok":true,"raw_bytes":R,"blocks":B,"crc32":"<8位小写十六进制>"}`；
   - 任何损坏（非法魔数、越界 `block_size`、非法 `flags`、`primary_index >= raw_len`、解码截断或超长游程溢出、`block_crc32` 失配、块总长不匹配或尾后垃圾字节）退出码 `1` 并输出 `{"ok":false,"error":"CORRUPT"}`。
3. `./bwtblock verify <in.bwtz>`：
   - 不落盘解压文件，在内存中逐块执行完整解码与 CRC32 完整性核验；
   - 成功退出码 `0` 输出 `{"op":"verify","ok":true,"raw_bytes":R,"blocks":B,"crc32":"<8位小写十六进制>"}`；损坏退出码 `1` 输出 `{"ok":false,"error":"CORRUPT"}`。
4. `./bwtblock bench`：
   - 构造总计 `3 MiB`（`3145728` 字节）混合载荷：
     - `1 MiB` 极端高重复与周期性数据（专测线性/防退化 BWT 排序不出现二次方退化）；
     - `1.5 MiB` 结构化日志与 JSON 文本；
     - `0.5 MiB` 伪随机高熵不可压缩载荷；
   - 执行完整分块压缩、内存全量解码还原、逐字节与 CRC32 一致性校验，输出单行 JSON：
     `{"ok":true,"raw_bytes":3145728,"compressed_bytes":...,"ratio":...,"blocks":12,"exact_match":true,"crc32":"...","seconds":...,"peak_rss_bytes":...}`。
   - 验收要求：`ok == true`、`exact_match == true`、`ratio >= 4.0`、`seconds <= 0.60`、峰值 RSS `<= 48 MiB`。
