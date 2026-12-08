# walpack (`WPK4`)

分段稀疏预写日志压缩归档容器解码与交叉校验工具（C11）。

## 命令入口

```bash
make all
make test
make asan
./walpack decode <archive.wpk>
./walpack bench
```

## 格式规范（全部小端序）

### 1. 文件头（32 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"WPK4"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `4`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许 LZ77 压缩段，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `seg_count` | `[1, 2048]`（否则 `BAD_HEADER`） |
| 12 | `uint64` | `index_offset` | 尾部索引表起始偏移，须 `>= 32` 且 `< file_size`（否则 `BAD_INDEX`） |
| 20 | `uint32` | `index_len` | 必须等于 `seg_count * 32`（否则 `BAD_INDEX`） |
| 24 | `uint32` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 28 | `uint32` | `hdr_crc32` | 前 28 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 32 字节返回 `TRUNCATED`；`index_offset + index_len < file_size` 返回 `TRAILING_DATA`，`index_offset + index_len > file_size` 返回 `TRUNCATED`。

### 2. 尾部段索引表（紧接最后一段之后，`seg_count` 项 × 32 字节）

每项 32 字节：
- `uint64 first_lsn`、`uint64 last_lsn`：`first_lsn >= 1 && first_lsn <= last_lsn`，且跨段满足 `seg[i].first_lsn > seg[i-1].last_lsn`（否则 `BAD_LSN`）
- `uint32 seg_offset`：各段物理区间 `[seg_offset, seg_offset + 20 + comp_len)` 必须从偏移 `32` 起无缝紧密顺序排列，且最后一段结束位置必须恰好等于 `index_offset`（任何重叠、空洞、乱序或越界返回 `BAD_OFFSET`）
- `uint32 comp_len`、`uint32 uncomp_len`：均在 `[1, 1048576]`；`codec == 0` 时须 `comp_len == uncomp_len`（否则 `BAD_LENGTH`）；`uncomp_len > comp_len * 32` 返回 `BOMB_LIMIT`
- `uint16 codec`：`0`=Raw，`1`=LZ77；文件头 `flags & 1 == 0` 时禁 `codec == 1`（否则 `BAD_CODEC`）
- `uint16 rec_count`：`[1, 8192]`（否则 `BAD_INDEX`）

### 3. 数据段（每段 20 字节段头 + `comp_len` 字节载荷）

段头 20 字节：
- `magic[4] = "SGMT"`（否则 `BAD_SEG_MAGIC`）
- `uint32 seg_id`：必须等于段序号 `0 .. seg_count-1`（否则 `BAD_SEG_HEADER`）
- `uint32 reserved`：必须为 `0`（否则 `BAD_SEG_HEADER`）
- `uint32 uncomp_len`：必须与索引表对应项一致（否则 `INDEX_MISMATCH`）
- `uint32 payload_crc32`：解压后 `uncomp_len` 字节的 IEEE CRC32（否则 `BAD_CRC`）

**LZ77 格式（`codec == 1`）**：循环读控制掩码 `ctrl`（LSB 优先逐位消费，满 `uncomp_len` 立即停读）；bit `0` 读 1 字面字节，bit `1` 读小端 `uint16 token`，`dist = (token >> 4) + 1`（`1..4096`），`len = (token & 0xF) + 3`（`3..18`）。距离越界、写出越界、输入提前耗尽或剩余未消费输入字节均返回 `BAD_LZ`。

### 4. 段内日志记录（连续 `rec_count` 条，须恰好消费至 `uncomp_len` 否则 `TRAILING_RECORD`）

每条记录头 8 字节：
- `uint32 lsn_delta`：段内第 0 条必须为 `0`（对应 `first_lsn`），后续记录必须 `>= 1`；段内最后一条累加得到的 LSN 必须精确等于 `last_lsn`（否则 `BAD_LSN`）
- `uint8 op`：`1`=PUT、`2`=DEL、`3`=CHKPT（否则 `BAD_OP`）
- `uint8 key_len`：`[1, 128]`（否则 `BAD_RECORD`）
- `uint16 val_len`：PUT 须 `[1, 4096]`；DEL 须 `0`；CHKPT 须 `8`（否则 `BAD_RECORD`）
- `key[key_len]`：严格有效 UTF-8 且不含 `\0` 字节（禁止过长编码、孤立 UTF-16 代理与超 `U+10FFFF`，否则 `BAD_UTF8`）
- `val[val_len]`：原始字节负载

### 5. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"segments":S,"records":R,"total_bytes":T,"last_lsn":L,"digest":"<16hex>"}`
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./walpack bench`：处理 `>= 32 MiB` 有效日志载荷，解码吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
