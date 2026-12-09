# ziphard

紧凑双表分块归档容器（本地头 LFH + 中央目录 CDH + 尾记录 EOCD）对抗解码与流式校验工具（C11，无第三方依赖）。

## 命令入口

```bash
make all
./ziphard decode <file>
./ziphard bench
make test
make asan
```

## 容器与编码规范（全部小端序）

### 1. 文件总体布局

```
[ 8B 文件头魔数 "ZPHD01\0\0" ]
[ 本地条目区：若干 LFH(24B) + name(name_len) + payload(comp_len) ]
[ 中央目录区：entry_count 条 CDH(32B) + name(name_len) ]
[ 24B 尾记录 EOCD ]
```

- **文件最小长度与魔数**：
  - 文件长度 `< 32`（不足 8B 魔数 + 24B EOCD）→ `TRUNCATED`；
  - 开头 8 字节不等于 `"ZPHD01\0\0"` → `BAD_MAGIC`。
- **24 字节尾记录 EOCD**（位于文件末尾 `[file_size - 24, file_size)`）：
  - `magic`（4B）：必须等于 `"ZPEO"`；若在文件末尾 24B 不是 `"ZPEO"`，但在更前位置存在合法 EOCD 或尾随数据导致末尾不匹配：具体规则为——扫描末尾 24B，若前 4B 不等于 `"ZPEO"`，检查文件内是否存在 `"ZPEO"` 后跟剩余字节：若 `file_size > 32` 且在 `[8, file_size - 24)` 中能找到偏移 `p` 满足 `memcmp(buf+p, "ZPEO", 4) == 0` 且其 `cd_offset + cd_size == p` 则报 `TRAILING_DATA`，否则报 `BAD_HEADER`；
  - `entry_count`（`uint32`）：必须 `>= 1` 且 `<= 65536`，否则 → `BAD_HEADER`；
  - `cd_offset`（`uint64`）：中央目录起始偏移；
  - `cd_size`（`uint32`）：中央目录总字节数；
  - `flags`（`uint32`）：必须为 `0`，否则 → `BAD_HEADER`。
  - **目录边界校验**：必须满足 `cd_offset >= 8`、`cd_size >= entry_count * 32` 且 `cd_offset + cd_size == eocd_offset`（`eocd_offset = file_size - 24`）；若 `cd_offset + cd_size > eocd_offset` 或 `cd_offset < 8` → `BAD_OFFSET`；若 `cd_offset + cd_size < eocd_offset` → `TRAILING_DATA`。

### 2. 中央目录项 CDH（每项 32B 固定头 + `name_len` 字节文件名）

依次紧密排列在 `[cd_offset, cd_offset + cd_size)` 中，读完 `entry_count` 条后必须恰好到达 `cd_offset + cd_size`（若中途超出目录区 → `TRUNCATED`；若仍有未消费字节 → `BAD_HEADER`）：
- `sig`（4B）：必须等于 `"CDH1"`，否则 → `BAD_HEADER`；
- `codec`（`uint8`）：`0` = 原始未压缩，`1` = LZ77 压缩；其它 → `BAD_CODEC`；
- `reserved`（`uint8`）：必须为 `0`，否则 → `BAD_HEADER`；
- `name_len`（`uint16`）：`1..255`（为 `0` 或 `> 255` → `UNSAFE_PATH`）；
- `raw_len`（`uint32`）：解压后原始长度（单条上限 `4,194,304` 即 4 MiB；全归档累计上限 `67,108,864` 即 64 MiB；超限 → `BOMB_LIMIT`）；
- `comp_len`（`uint32`）：负载字节数（单条上限 `8,388,608` 即 8 MiB，超限 → `BOMB_LIMIT`）；
- `crc32`（`uint32`）：原始未压缩数据的标准 IEEE CRC32；
- `local_offset`（`uint64`）：对应本地条目头 LFH 在文件中的起始偏移；
- `reserved2`（`uint32`）：必须为 `0`，否则 → `BAD_HEADER`；
- 随后紧跟 `name_len` 字节路径名 `name`。

### 3. 路径规范化与大小写重名检查

对每条 CDH 的 `name` 执行安全校验：
- 必须为严格合法 RFC 3629 UTF-8；
- 长度须在 `1..255`，不得包含 NUL (`\0`)、反斜杠 (`\`)、冒号 (`:`)、控制字符 (`0x01..0x1F`, `0x7F`)；
- 不得为空、不得以 `/` 开头或结尾、不得包含连续 `//`；
- 按 `/` 切分后的任一段不得为 `.` 或 `..`；
- 违反上述任一规则 → `UNSAFE_PATH`。
- 将所有合法路径按 ASCII 字母转小写规范化后去重检查：若存在两个及以上条目规范化后相同 → `DUPLICATE_PATH`。

### 4. 物理区间界限、重叠炸弹与本地头 LFH 双表一致

- 每条目录项对应的本地条目物理区间为 `[local_offset, local_offset + 24 + name_len + comp_len)`：
  - 若 `local_offset < 8` 或 `local_offset + 24 + name_len + comp_len > cd_offset`（含整数溢出）→ `BAD_OFFSET`；
  - 将全部条目的物理区间按 `local_offset` 升序排列，若任意相邻两条满足 `prev_end > cur_start` → `OVERLAP_BOMB`。
- **24 字节本地头 LFH**（位于 `local_offset`，后跟 `lfh_name_len` 字节文件名与 `comp_len` 字节负载）：
  - `sig`（4B）：必须等于 `"LFH1"`，否则 → `META_MISMATCH`；
  - `codec`（`uint8`）、`reserved`（`uint8`）、`name_len`（`uint16`）、`raw_len`（`uint32`）、`comp_len`（`uint32`）、`crc32`（`uint32`）、`reserved2`（`uint32`）以及随后 `name_len` 字节文件名，必须与对应 CDH **逐字段逐字节完全一致**（且 `reserved == 0`、`reserved2 == 0`），任一不一致 → `META_MISMATCH`。

### 5. 内层压缩流与 CRC32 校验

- `codec == 0`：必须满足 `comp_len == raw_len`（否则 → `BAD_BITSTREAM`）；负载即为原始数据。
- `codec == 1`（LZ77 字节令牌流）：
  - 依次读取 1B `tag`：
    - `tag < 0x80`：字面量长度 `lit = tag + 1`（`1..128`），原样拷贝随后 `lit` 字节；
    - `tag >= 0x80`：回溯拷贝长度 `mlen = (tag & 0x7F) + 3`（`3..130`），紧跟 2B 大端无符号整数 `dist`（须满足 `1 <= dist <= 32768` 且 `dist <= out_pos`）；支持 `dist < mlen` 重叠逐字节拷贝；
  - 任一异常（输入不足、输出超 `raw_len`、`dist == 0`、`dist > 32768`、`dist > out_pos`、流结束时 `out_pos != raw_len` 或仍有未消费输入字节）→ `BAD_BITSTREAM`。
- 对解压后的 `raw_len` 字节计算标准 IEEE CRC32，与头部 `crc32` 不符 → `BAD_CRC`。

## 输出格式

- 成功（退出码 `0`）：`{"ok":true,"entries":E,"raw_bytes":B,"digest":"16hex"}`
  - `digest` 为按 CDH 顺序将每个条目的 `name`、单字节 `0x00` 与解压后原始字节依次送入 64-bit FNV-1a（初始 `0xcbf29ce484222325ULL`，乘子 `0x100000001b3ULL`）得到的 16 位小写十六进制摘要。
- 失败（退出码 `1`）：`{"ok":false,"error":"<CODE>"}`。

## Benchmark

`./ziphard bench` 在临时文件生成并流式校验解码 32 MiB（解压后总原始字节 `>= 33,554,432`）固定种子混合压缩双表归档，输出 JSON 含 `ok`、`entries`、`raw_bytes`、`digest`、`seconds`、`mib_per_sec`。标准目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
