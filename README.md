# tarpack

紧凑块压缩归档器与流式对抗校验工具（`ARK3` 格式，C11，无第三方依赖）。

## 构建与命令
- `make`：编译发布版 `tarpack`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `tarpack_asan` 并运行对抗自检
- `make test`：运行基础单元测试
- `make bench`：生成 20 MiB 多文件压缩归档并报告流式校验吞吐与峰值驻留内存

## CLI
- `tarpack gen <out.ark> <files> <seed>`：生成含嵌套目录、合法相对软链与压缩文件的合法归档，输出 JSON。
- `tarpack verify <in.ark>`：全流式校验容器、路径安全与比特流解压并计算摘要：
  - 合法时退出码 `0`，stdout 输出一行 JSON：
    `{"ok":true,"entries":E,"total_bytes":B,"digest":"<16hex>","seconds":T,"max_rss":R}`
  - 非法时退出码 `1`，stdout 输出一行 JSON：
    `{"ok":false,"error":"<CODE>","offset":O}`
- `tarpack bench`：生成约 20 MiB 归档并校验解压，输出含吞吐 `mb_s`、耗时 `seconds` 与 `max_rss` 的 JSON。

## `ARK3` 归档与比特流规范
1. **文件头（16 字节，小端）**：`magic="ARK3"(4B)`、`version=3(u16)`、`flags=0(u16)`、`entry_count(u32)`、`hdr_crc32(u32)`（前 12 字节 IEEE CRC32）。总解压字节 `<= 33554432`（32 MiB），末尾不得有尾随字节。
2. **条目头（128 字节，小端）**：
   - `name[64]`：规范相对路径（无 NUL 时最长 64 字节），必须为合法 UTF-8，不得为空、不得以 `/` 开头、不得含反斜杠 `\`、控制字符（`<0x20` 或 `0x7F`）、空段 `//`、`.` 或 `..` 段、不得以 `/` 结尾；同一归档内路径不得重复，且已声明的普通文件/软链不得作为后续条目的父目录（反之亦然）。
   - `linkname[32]`：仅 `type=='2'`（软链）时必须非空，目标路径相对软链所在目录解析后不得逃逸归档根（不得以 `/` 开头或向上越出根目录、不得含反斜杠或控制字符）；普通文件与目录必须全零。
   - `size_oct[12]`：ASCII 八进制原始大小（允许前导/尾随空格与 NUL，其余仅限 `'0'..'7'`，且至少一位数字），单文件上限 `4194304`（4 MiB）。
   - `comp_size(u32)`、`method(u8: 0=STORE, 1=BITPACK_LZ)`、`type(u8: '0'=REG, '2'=SYMLINK, '5'=DIR)`、`pad(u16=0)`、`data_crc32(u32)`（原始数据 IEEE CRC32）、`meta_crc32(u32)`（前 124 字节 IEEE CRC32）。
   - `DIR`/`SYMLINK` 必须 `raw_size == 0 && comp_size == 0 && method == 0`；`method==0` 必须 `comp_size == raw_size`。
3. **内层比特流压缩 `BITPACK_LZ`（`method=1`，LSB-first）**：
   - `flag=0`（1 bit）后接 8 bits 字面量字节；
   - `flag=1`（1 bit）后接 4 bits 长度编码 `lc`（`M = lc + 3`，3..18）与 10 bits 距离编码 `dc`（`D = dc + 1`，1..1024），`D < M` 按重叠逐字节递推拷贝。
   - 严检比特不越界、`D <= out_pos`、`out_pos + M <= raw_size`；解压完恰好 `out_pos == raw_size`，且末字节剩余高填充位必须全 0、无多余未消费整字节。
4. **摘要口径**：以 FNV-1a 64-bit（初始 `0xcbf29ce484222325`，素数 `0x100000001b3`）按条目顺序喂入 `type(u8)`、`name`、`0x00`、`linkname`、`0x00`、`raw_size(u32 LE)` 与原始文件内容字节。

## 指标要求
- 正常归档摘要严格一致，全部畸形归档与比特流对抗样本返回退出码 1 且无崩溃；
- 25 MiB 基准归档校验吞吐 `>= 90 MB/s`、峰值驻留内存 `<= 12 MiB`；
- `make asan` 零内存错误与未定义行为报告。
