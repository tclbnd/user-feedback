# msgpackx

紧凑严格规范 MessagePack + LZ77 压缩归档容器对抗解码与流式校验工具（C11，无第三方依赖）。

## 命令入口

```bash
make all
./msgpackx decode <file>
./msgpackx bench
make test
make asan
```

## 容器与编码规范

### 1. 外层归档容器（小端序）

- **16 字节文件头**：`magic = "MPKA01\0\0"`（8B）、`record_count`（`uint32`）、`flags`（`uint32`，须为 `0`）。
  - 文件不足 16B → `TRUNCATED`；魔数不符 → `BAD_MAGIC`；`record_count == 0` 或 `flags != 0` → `BAD_HEADER`。
- **随后紧跟 `record_count` 条记录**，每条 14 字节记录头 + `comp_len` 字节负载：
  - `codec`（`uint8`：`0` = 原始，`1` = LZ77；其它 → `BAD_CODEC`）；
  - `reserved`（`uint8`，须为 `0`，否则 → `BAD_HEADER`）；
  - `raw_len`（`uint32`：单条上限 `4,194,304` 即 4 MiB，全文件累计上限 `67,108,864` 即 64 MiB，超限 → `BOMB_LIMIT`；`raw_len == 0` → `BAD_MSGPACK`）；
  - `comp_len`（`uint32`：`comp_len == 0` 或 `codec == 0 && comp_len != raw_len` → `BAD_BITSTREAM`；`comp_len > 8,388,608` → `BOMB_LIMIT`）；
  - `crc32`（`uint32`：原始解压数据的标准 IEEE CRC32，不符 → `BAD_CRC`）。
- 中途文件不足 → `TRUNCATED`；读完所有记录后文件仍有剩余字节 → `TRAILING_DATA`。

### 2. 内层 `codec == 1` LZ77 令牌流

- 依次读取 1B `tag`：`tag < 0x80` 拷贝随后 `lit = tag + 1`（`1..128`）字节字面量；`tag >= 0x80` 读取 2B 大端 `dist`（须满足 `1 <= dist <= 32768` 且 `dist <= out_pos`）回溯拷贝 `mlen = (tag & 0x7F) + 3`（`3..130`）字节（支持 `dist < mlen` 重叠拷贝）。
- 任一异常（输入不足、输出超 `raw_len`、非法 `dist`、结束时 `out_pos != raw_len` 或输入有残余字节）→ `BAD_BITSTREAM`。

### 3. 严格规范 MessagePack 校验（大端序载荷）

每条记录解压后的 `raw_len` 字节必须恰好构成 **1 个完整的 MessagePack 值**（无截断、无尾随字节，否则 → `BAD_MSGPACK`），最大嵌套深度为 `32`（顶层值深度为 `1`，超出 `32` → `DEPTH_LIMIT`）：
- **基本常量**：`nil (0xC0)`、`false (0xC2)`、`true (0xC3)`；禁用 `0xC1` 及全部 `ext` 类型（`0xC7..0xC9`、`0xD4..0xD8`）→ `BAD_MSGPACK`。
- **最短整数编码**：
  - `positive fixint (0x00..0x7F)`、`negative fixint (0xE0..0xFF)`；
  - `uint8 (0xCC)` 值须 `>= 128`；`uint16 (0xCD)` 须 `>= 256`；`uint32 (0xCE)` 须 `>= 65536`；`uint64 (0xCF)` 须 `>= 4294967296`；
  - `int8 (0xD0)` 值须在 `[-128, -33]`；`int16 (0xD1)` 须在 `[-32768, -129]`；`int32 (0xD2)` 须在 `[-2147483648, -32769]`；`int64 (0xD3)` 须 `< -2147483648`；
  - 违反最短编码规则 → `NON_CANONICAL`。
- **浮点数**：`float32 (0xCA)` 与 `float64 (0xCB)` 禁止 `NaN`、`+Inf`、`-Inf` 及负零 `-0.0` → `NON_CANONICAL`。
- **字符串与二进制**：
  - `fixstr (0xA0..0xBF)`、`str8 (0xD9)`（`len >= 32`）、`str16 (0xDA)`（`len >= 256`）、`str32 (0xDB)`（`len >= 65536`）；内容须严格合法 RFC 3629 UTF-8（非法 UTF-8 → `BAD_MSGPACK`，非最短长度前缀 → `NON_CANONICAL`）；
  - `bin8 (0xC4)`、`bin16 (0xC5)`（`len >= 256`）、`bin32 (0xC6)`（`len >= 65536`）；非最短长度前缀 → `NON_CANONICAL`。
- **数组与映射**：
  - `fixarray (0x90..0x9F)`、`array16 (0xDC)`（`len >= 16`）、`array32 (0xDD)`（`len >= 65536`）；`fixmap (0x80..0x8F)`、`map16 (0xDE)`（`len >= 16`）、`map32 (0xDF)`（`len >= 65536`）；非最短长度前缀 → `NON_CANONICAL`；
  - 映射中每个键必须为合法规范字符串（非字符串键 → `BAD_MAP_KEY`）；同一映射内任意重复键 → `DUPLICATE_KEY`；若键互不重复但未按无符号字节字典序严格递增（`prev_key < cur_key`）→ `NON_CANONICAL`。

## 输出格式

- 成功（退出码 `0`）：`{"ok":true,"records":R,"values":V,"raw_bytes":B,"digest":"16hex"}`（`values` 为全文件所有 MessagePack 值节点总数，映射的键与值均各计入节点数；`digest` 为按记录顺序将全部解压后原始字节喂入 64-bit FNV-1a 的 16 位小写十六进制）。
- 失败（退出码 `1`）：`{"ok":false,"error":"<CODE>"}`。

## Benchmark

`./msgpackx bench` 生成并流式校验解码 32 MiB（`>= 33,554,432` 解压字节）混合压缩规范 MessagePack 归档，输出 JSON 含 `ok`、`records`、`values`、`raw_bytes`、`digest`、`seconds`、`mib_per_sec`。目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
