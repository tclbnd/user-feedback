# diffpack (`DFP2`)

面向基础镜像的紧凑二进制增量补丁归档容器（COPY/INSERT/ZERO 指令流 + LZ77 位流）解包与对抗校验工具（C11，零外部依赖）。

## 命令入口

```bash
make all
make test
make asan
./diffpack apply <file.dfp>
./diffpack bench
```

## 格式规范（所有整数字段均为小端序）

### 1. 文件头（32 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"DFP2"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `2`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许压缩 INSERT 数据块，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `patch_count` | `[1, 1024]`（否则 `BAD_HEADER`） |
| 12 | `uint32` | `base_len` | `[1, 1048576]`（否则 `BAD_HEADER`） |
| 16 | `uint32` | `max_target_len` | `[1, 262144]`（单版本镜像上限，否则 `BAD_HEADER`） |
| 20 | `uint32` | `max_total_out` | `[1, 268435456]`（全文件累计展开上限，否则 `BAD_HEADER`） |
| 24 | `uint32` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 28 | `uint32` | `hdr_crc32` | 前 28 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 32 字节返回 `TRUNCATED`；读完基础镜像块与 `patch_count` 条补丁记录后若有剩余字节返回 `TRAILING_DATA`。

### 2. 基础镜像块（紧随文件头，12 字节块头 + `base_len` 字节数据）

- `magic[4] = "DBAS"`（否则 `BAD_BASE_MAGIC`）
- `uint32 len`：必须等于文件头 `base_len`（否则 `BAD_LENGTH`）
- `uint32 crc32`：基础镜像数据的 IEEE CRC32（否则 `BAD_CRC`）

### 3. 补丁记录（连续 `patch_count` 条，每条 40 字节记录头 + `ops_len` 字节指令流 + `ins_comp_len` 字节插入数据块）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"DPAT"`（否则 `BAD_PATCH_MAGIC`） |
| 4 | `uint16` | `codec` | `0`=Raw，`1`=LZ77；`flags & 1 == 0` 时禁 `codec == 1`（否则 `BAD_CODEC`） |
| 6 | `uint16` | `reserved` | 必须为 `0`（否则 `BAD_PATCH_HEADER`） |
| 8 | `uint32` | `version_id` | `[1, 1048575]`（否则 `BAD_VERSION_ID`），全文件不得重复（否则 `DUP_VERSION`） |
| 12 | `uint32` | `parent_id` | `0`=以基础镜像为父版本；非 `0` 时必须等于某条更早补丁记录的 `version_id`（否则 `MISSING_PARENT`）；等于自身 `version_id` 返回 `DEP_CYCLE` |
| 16 | `uint32` | `op_count` | `[1, 65536]`（否则 `BAD_LENGTH`） |
| 20 | `uint32` | `ops_len` | `[1, 262144]`（否则 `BAD_LENGTH`） |
| 24 | `uint32` | `ins_comp_len` | `[0, 262144]`（否则 `BAD_LENGTH`） |
| 28 | `uint32` | `ins_raw_len` | `[0, 262144]`；`codec == 0` 须与 `ins_comp_len` 相等；`ins_comp_len == 0` 时须为 `0`；`ins_raw_len > ins_comp_len * 32` 返回 `BOMB_LIMIT`（其余长度违规 `BAD_LENGTH`） |
| 32 | `uint32` | `target_len` | `[1, max_target_len]`（否则 `BAD_LENGTH`） |
| 36 | `uint32` | `target_crc32` | 本版本目标镜像的 IEEE CRC32（否则 `BAD_CRC`） |

**LZ77 位流格式（`codec == 1`）**：循环读控制掩码 `ctrl`（LSB 优先，输出满 `ins_raw_len` 立即停读，且该掩码剩余未使用比特必须全为 `0`）；bit `0` 读 1 字面字节，bit `1` 读 3 字节小端 `token`，`dist = token >> 6`、`len = (token & 0x3F) + 3`，要求 `1 <= dist <= 4096`、`dist <= 已输出字节数`、`已输出 + len <= ins_raw_len`；距离非法、回溯越界、输入截断或存在多余输入字节返回 `BAD_LZ`。

### 4. 指令流语义（恰好 `op_count` 条指令并消费全部 `ops_len` 字节）

每条指令为 1 字节操作码加若干无符号 LEB128 变长整数：

- `0x01` COPY：`src_off`、`len`，从父版本镜像拷贝 `[src_off, src_off + len)`；要求 `src_off + len <= parent_len`（按 64 位比较，越界或回绕返回 `COPY_RANGE`）
- `0x02` INSERT：`len`，从本补丁解压后的插入数据块顺序取 `len` 字节（不足返回 `INSERT_UNDERRUN`）
- `0x03` ZERO：`len`，输出 `len` 个零字节
- 其他操作码返回 `BAD_OPCODE`

约束：

- 变长整数最多 5 字节、必须为最短编码（多字节编码的末字节不得为 `0x00`）、值须落在 `uint32` 范围（否则 `BAD_VARINT`）；在指令流内读越界返回 `TRUNCATED`
- 任一 `len` 为 `0` 或超过 `262144` 返回 `BAD_OP_LEN`
- 指令流提前读完返回 `TRUNCATED`，`op_count` 条指令后仍有剩余字节返回 `TRAILING_OPS`
- 插入数据块未被完全消费返回 `TRAILING_INSERT`
- 累计输出字节数与 `target_len` 不符返回 `BAD_TARGET_LEN`
- 同时需要保留的父版本镜像超过 `4` 份返回 `VERSION_LIMIT`；全文件累计目标镜像字节数超过 `max_total_out` 返回 `EXPAND_LIMIT`

### 5. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"patches":P,"ops":N,"total_bytes":T,"digest":"<16hex>"}`，`digest` 为按补丁顺序对各目标镜像字节做 FNV-1a 64 位累积
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./diffpack bench`：展开 `>= 32 MiB` 目标镜像字节，吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`
