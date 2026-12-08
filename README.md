# packidx (`IDX3` 分块有序索引容器)

纯 C11 前缀差分键压缩与块级 LZ 压缩有序 KV 索引容器 `IDX3` 构建、扫描与校验工具（零第三方依赖）。

## 构建与命令
- `make`：构建 `./packidx`
- `make test`：运行基础单元测试
- `make asan`：构建 `./packidx_asan` 并运行 ASan/UBSan 诊断测试
- `make bench`：运行 32 MiB 规模全量扫描校验基准
- `./packidx build <sorted.tsv> <out.idx3> [--lz]`
- `./packidx scan <in.idx3> [--get <key>]`：成功退出 0 并输出 JSON；失败退出 1 并输出 `{"ok":false,"error":"<CODE>"}`。

## 容器二进制布局（全部小端序）
1. **文件头（8 字节）**：固定魔数 `IDX3\x00\x01\r\n`（不符报 `BAD_MAGIC`）。
2. **数据块区**：紧随文件头顺序存放各数据块；每块载荷为若干前缀压缩条目，可选采用块级 LZ 压缩。
3. **可选 Bloom 过滤块**：若 Footer 中 `bloom_len > 0`，则位于 `[bloom_offset, bloom_offset + bloom_len)`，不得与目录区或数据块重叠，格式为 `[bit_count:u32][bit_bytes:(bit_count+7)/8][crc32:u32]`（`bit_count > 0`、`bloom_len <= 1 MiB`、CRC 错报 `BAD_CRC`，其余错报 `BAD_BLOOM`；`bloom_len == 0` 时 `bloom_offset` 必须为 0）。
4. **目录块（位于 `[dir_offset, dir_offset + dir_len)`）**：由 `block_count` 条 28 字节块描述符 + 4 字节目录 IEEE CRC32 组成（`dir_len == block_count * 28 + 4`，`block_count <= 65536`）：
   - 每条描述符：`[offset:u64][comp_len:u32][uncomp_len:u32][codec:u8][flags:u8][reserved:u16][crc32:u32][entry_count:u32]`；
   - `codec` 仅允 `0`(原始) 或 `1`(LZ 压缩)，`flags==0` 且 `reserved==0`（违者 `BAD_BLOCK`）；`codec==0` 时须 `comp_len == uncomp_len`；单块 `uncomp_len <= 16 MiB` 且全部块 `uncomp_len` 之和 `<= 64 MiB`（超限 `BOMB_LIMIT`）；
   - 各块 `[offset, offset + comp_len)` 须位于 `[8, data_end]` 内且严格单调不重叠（违者 `BAD_OFFSET`），CRC32 不符报 `BAD_CRC`，各块 `entry_count` 之和须等于 Footer `total_keys`（不符报 `BAD_COUNT`）。
5. **文件尾 Footer（末 40 字节）**：`[dir_offset:u64][dir_len:u32][block_count:u32][total_keys:u64][bloom_offset:u64][bloom_len:u32][foot_magic:4B="3XDI"]`（尾魔数或目录范围非法报 `BAD_FOOTER`）。
6. **块级 LZ 压缩格式（`codec == 1`）**：
   - 顺序控制字节：`0x00..0x7F` 表示后接 `ctrl + 1` 字节字面量；`0x80..0xFF` 表示回溯拷贝，长度 `(ctrl & 0x7F) + 3`（`3..130`），后接 `u16_le dist`（`1..65535`），支持 `dist < len` 重叠拷贝；
   - 严格校验 `dist >= 1`、`dist <= dp`、`dp + len <= uncomp_len`、解压结束时输入精确耗尽（违者 `BAD_COMPRESS`，提前 EOF 报 `TRUNCATED`）。
7. **块内条目格式与全局排序约束**：
   - 每条记录为 `[shared_len:u32 varint][unshared_len:u32 varint][val_len:u32 varint][key_suffix:unshared_len][val:val_len]`（LEB128 最多 5 字节且第 5 字节高 4 位须为 0，溢出报 `BAD_VARINT`）；
   - 每块首条 `shared_len` 必须为 0，其余条 `shared_len` 不得超过块内前一条完整键长（违者 `BAD_PREFIX`）；完整键长须在 `1..65536` 字节（违者 `BAD_KEY`）；
   - 跨全文件全部键必须严格字典序递增（相等或倒序报 `BAD_ORDER`）；读完 `entry_count` 条后必须精确到达块尾（多余字节报 `TRAILING_BYTES`）；
   - 摘要 `digest`：对每条记录依次用 `key || 0x1F || val` 更新 64 位 FNV-1a。
8. **错误码集合**：`BAD_MAGIC`, `TRUNCATED`, `BAD_FOOTER`, `BAD_BLOOM`, `BAD_CRC`, `BAD_BLOCK`, `BAD_OFFSET`, `BAD_COUNT`, `BOMB_LIMIT`, `BAD_COMPRESS`, `BAD_VARINT`, `BAD_PREFIX`, `BAD_KEY`, `BAD_ORDER`, `TRAILING_BYTES`。

## 指标要求
- 全部合法原始/压缩索引扫描与查询准确，60+ 畸形对抗语料全部优雅拒绝且 ASan/UBSan 零崩溃零报错；
- 32 MiB 基准扫描吞吐 `>= 110 MiB/s`，峰值驻留内存 `<= 12 MiB`。
