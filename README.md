# asnpack

紧凑 DER/ASN.1 压缩归档容器解码与对抗校验工具。支持原始与 LZ77 压缩记录的流式解码、严格 X.690 DER 规范校验与精确错误码映射。

## 命令入口

```bash
make all
./asnpack decode <file>
./asnpack bench
make test
make asan
```

## 容器与编码规范

### 1. 外层归档格式（小端序）

- **16 字节文件头**：`magic = "ASNP01\0\0"`（8 字节）、`record_count`（`uint32`）、`flags`（`uint32`，须为 `0`）。
  - 魔数不符 → `BAD_MAGIC`；文件不足 16 字节 → `TRUNCATED`；`flags != 0` 或 `record_count == 0` → `BAD_HEADER`。
- **随后紧跟 `record_count` 条连续记录**，每条 14 字节记录头 + `comp_len` 字节负载：
  - `codec`（`uint8`：`0` = 原始 DER，`1` = LZ77 压缩；其它 → `BAD_CODEC`）
  - `reserved`（`uint8`，须为 `0`，否则 → `BAD_HEADER`）
  - `raw_len`（`uint32`，声明解压后 DER 字节数；单条上限 `4,194,304`（4 MiB），全文件累计 `raw_len` 上限 `67,108,864`（64 MiB），超限 → `BOMB_LIMIT`；`raw_len == 0` → `BAD_DER`）
  - `comp_len`（`uint32`，负载字节数；`comp_len == 0` 或 `codec == 0 && comp_len != raw_len` → `BAD_BITSTREAM`；`comp_len > 8,388,608` → `BOMB_LIMIT`）
  - `crc32`（`uint32`，标准 IEEE CRC32，校验解压后的 `raw_len` 字节原始 DER 数据；不符 → `BAD_CRC`）
- 读完所有记录后文件若仍有未消费字节 → `TRAILING_DATA`；中途文件不足 → `TRUNCATED`。

### 2. 内层 `codec == 1` LZ77 位流格式

负载为连续 token 序列，直至输出满 `raw_len` 且输入恰好耗尽 `comp_len`：
- 读取 1 字节 `tag`：
  - `tag < 0x80`：字面量段，长度 `lit = tag + 1`（`1..128`），紧随 `lit` 字节原样拷贝至输出；
  - `tag >= 0x80`：回溯复制段，长度 `mlen = (tag & 0x7F) + 3`（`3..130`），紧随 2 字节大端无符号整数 `dist`（合法范围 `1..32768` 且 `dist <= out_pos`）；允许 `dist < mlen` 重叠复制（逐字节拷贝）。
- 任一情形（输入不足、输出超 `raw_len`、`dist == 0`、`dist > 32768`、`dist > out_pos`、结束时 `out_pos != raw_len` 或输入有剩余字节）一律报 `BAD_BITSTREAM`。

### 3. 严格 DER (X.690) 规范校验

每条记录解压后的 `raw_len` 字节必须恰好构成 **1 个完整的 DER 元素**（无尾随字节，否则 `BAD_DER`），递归嵌套深度最大为 `32` 层（顶层元素深度为 `1`，超出 `32` → `DEPTH_LIMIT`）：

- **Tag 规则**：仅支持单字节短标签（`tag & 0x1F != 0x1F`）；
  - 允许构造类型（bit5 `0x20` 必须为 1）：`SEQUENCE (0x30)`、`SET (0x31)`、显式上下文标签 `0xA0..0xA3`；
  - 允许原生类型（bit5 `0x20` 必须为 0）：`BOOLEAN (0x01)`、`INTEGER (0x02)`、`BIT STRING (0x03)`、`OCTET STRING (0x04)`、`NULL (0x05)`、`OID (0x06)`、`UTF8String (0x0C)`；
  - 若上述原生类型被错误设置了 constructed 位（如 `0x24` 构造 `OCTET STRING`、`0x23` 构造 `BIT STRING`、`0x2C` 构造 `UTF8String`）→ `NON_CANONICAL`；
  - 若上述构造类型缺失 constructed 位或出现其他未知标签 → `BAD_DER`。
- **Length 规则**：
  - 长度字节 `0x80`（不定长编码）→ `NON_CANONICAL`；
  - 长形式 `0x80 | k`：`k > 4` → `BAD_DER`；长度字节不足或超出父容器边界 → `BAD_DER`；首字节为 `0x00`（冗余前导零）或总值 `< 128`（非最短编码）→ `NON_CANONICAL`。
- **值域规范规则**：
  - `BOOLEAN (0x01)`：长度须为 `1`（否则 `BAD_DER`）；取值仅允许 `0x00` 或 `0xFF`（其他值 → `NON_CANONICAL`）；
  - `INTEGER (0x02)`：长度须 `>= 1`（否则 `BAD_DER`）；长度 `>= 2` 时禁止冗余前导符号位（首字节 `0x00` 且次字节 `< 0x80`，或首字节 `0xFF` 且次字节 `>= 0x80` → `NON_CANONICAL`）；
  - `BIT STRING (0x03)`：长度须 `>= 1`、`unused = val[0] <= 7`，且长度 `== 1` 时 `unused == 0`（违反 → `BAD_DER`）；当 `unused > 0` 时，末字节低 `unused` 位必须全为 `0`（`val[len-1] & ((1 << unused) - 1) != 0` → `NON_CANONICAL`）；
  - `NULL (0x05)`：长度须为 `0`（否则 `BAD_DER`）；
  - `OID (0x06)`：长度 `>= 1` 且末字节最高位为 `0`（否则 `BAD_DER`）；每个 base-128 编码子标识符不得以 `0x80` 开头（否则 `NON_CANONICAL`），单子标识符连续高位 1 字节数不得超过 8（否则 `BAD_DER`）；
  - `UTF8String (0x0C)`：内容须为严格合法 RFC 3629 UTF-8（否则 `BAD_DER`）；
  - `SET (0x31)`：子元素按其原始编码字节切片（含 tag+length+value）执行无符号字典序比较，相邻子元素必须满足前项 `<=` 后项（严格非递减，违反 → `NON_CANONICAL`）。

## 输出格式

- 成功（退出码 `0`）：`{"ok":true,"records":R,"nodes":N,"raw_bytes":B,"digest":"16hex"}`（`nodes` 为全部记录的 DER 节点总数，`digest` 为按记录顺序将全部解压后原始 DER 字节送入 64 位 FNV-1a 的 16 位小写十六进制摘要）。
- 失败（退出码 `1`）：`{"ok":false,"error":"<CODE>"}`。

## Benchmark

`./asnpack bench` 生成并流式解码 32 MiB（解压后原始字节 `>= 33,554,432`）固定种子混合压缩 DER 归档，输出 JSON 含 `ok`、`records`、`nodes`、`raw_bytes`、`digest`、`seconds`、`mib_per_sec`。标准目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
