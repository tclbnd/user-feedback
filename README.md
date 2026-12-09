# ebpfchk

紧凑 eBPF 字节码程序容器与只读映射初始化数据校验工具（C11 零第三方依赖）。

## 构建与运行

```sh
make all
./ebpfchk verify <file.ebpf>
./ebpfchk bench
make test
make asan
```

## 容器格式规范

### 文件头（16 字节，小端）
| 偏移 | 大小 | 字段 | 要求 |
|---|---:|---|---|
| 0 | 8 | `magic` | `EBPF01\0\0` |
| 8 | 4 | `section_count` | `1..1024`（至少含 1 个 `PROG` 节） |
| 12 | 4 | `flags` | 必须为 `0` |

### 节头（22 字节，小端）
| 偏移 | 大小 | 字段 | 要求 |
|---|---:|---|---|
| 0 | 1 | `sec_type` | `1=PROG`, `2=MAP_DEF`, `3=ZMAP_DATA` |
| 1 | 1 | `codec` | `0=RAW`, `1=LZ77`（仅 `ZMAP_DATA` 允许 `1`） |
| 2 | 2 | `reserved` | 必须为 `0` |
| 4 | 2 | `name_len` | `1..64`，字符集 `[A-Za-z0-9_.-]`，禁含 `..`，全包唯一 |
| 6 | 4 | `raw_len` | 单节 `<= 4 MiB`，全包累计 `<= 64 MiB`；`codec=0` 时必须等于 `comp_len` |
| 10 | 4 | `comp_len` | 载荷字节长度，不可超出文件剩余长度 |
| 14 | 4 | `crc32` | 解压后 `raw_len` 字节的 IEEE CRC-32 |
| 18 | 4 | `sec_id` | `PROG` 为 `0`；`MAP_DEF` 为 `1..65535` 且唯一；`ZMAP_DATA` 引用先前已声明的 `MAP_DEF` ID 且每张映射最多初始化一次 |

节头后紧跟 `name_len` 字节节名与 `comp_len` 字节载荷。全部节结束后不得有尾随多余字节。

### LZ77 压缩流（`codec=1`）
顺序读取 token 字节：
- `tok < 0x80`：字面量段，长度 `len = (tok & 0x7F) + 1`，后跟 `len` 字节原始数据；
- `tok >= 0x80`：回溯拷贝，长度 `len = (tok & 0x7F) + 3`，后跟 2 字节**大端**无符号距离 `dist`（`1 <= dist <= 32768` 且 `dist <= out_pos`），支持 `dist < len` 的重叠拷贝。

输入截断、非法距离或解码完毕后仍有未消费输入报 `BAD_BITSTREAM`；输出超 `raw_len` 报 `BOMB_LIMIT`；输出字节数不等于 `raw_len` 报 `SIZE_MISMATCH`。

### 映射节规范
- `MAP_DEF`：`raw_len == 16`，包含 4 个小端 `uint32_t`：`map_type`（`1=HASH`, `2=ARRAY`）、`key_size`（`1..256`，ARRAY 必须为 `4`）、`value_size`（`1..4096`）、`max_entries`（`1..65536`），且 `(key_size + value_size) * max_entries <= 16 MiB`。
- `ZMAP_DATA`：前 4 字节小端 `entry_count <= max_entries`，后跟 `entry_count * (key_size + value_size)` 字节条目；所有键唯一，且 ARRAY 的 4 字节小端键 `< max_entries`。

### 字节码节规范（`PROG`）
8 字节小端指令流，共 `1..4096` 槽。每槽布局：`opcode(u8), dst:4|src:4(u8), off(i16), imm(i32)`。
- ALU64 立即数（`0x07,0x17,0x27,0x37,0x47,0x57,0x67,0x77,0x97,0xA7,0xB7`）：`dst in 0..9`, `src==0`, `off==0`；`DIV(0x37)/MOD(0x97)` 禁止 `imm==0`（`DIV_BY_ZERO`）；`LSH(0x67)/RSH(0x77)` 要求 `0 <= imm < 64`。
- ALU64 寄存器（`0x0F,0x1F,0x2F,0x3F,0x4F,0x5F,0x6F,0x7F,0x9F,0xAF,0xBF`）：`dst in 0..9`, `src in 0..10`, `off==0`, `imm==0`。
- `LD_IMM64 (0x18)`：占 2 槽（不可位于末槽），`dst in 0..9`, `src in {0,1}`, `off==0`，次槽 `opcode==0, regs==0, off==0`；`src==1` 时 `imm` 必须引用先前已声明的 `MAP_DEF` 且次槽 `imm==0`；任何跳转不得落入次槽。
- 栈/内存访问：`LDX_MEM (0x79 u64, 0x61 u32)`（`dst in 0..9, src in 0..10, imm==0`）与 `STX_MEM (0x7B u64, 0x63 u32)`（`dst in 0..10, src in 0..10, imm==0`）；若基址为 `R10`，偏移 `off` 须落在 `[-512, -width]` 且按 `width` 对齐（`BAD_STACK`）。
- 跳转：`JA (0x05)`（`regs==0, imm==0`），`J{EQ,GT,GE,NE}_IMM (0x15,0x25,0x35,0x55)`（`dst in 0..10, src==0`），`J{EQ,GT,GE,NE}_REG (0x1D,0x2D,0x3D,0x5D)`（`dst,src in 0..10, imm==0`）；目标 `pc + 1 + off` 须在合法槽界内且不落入 `LD_IMM64` 次槽（`BAD_JUMP`）。
- 辅助调用：`CALL (0x85)`（`regs==0, off==0`，`imm` 属于 `{1,2,3,5,6,12,14}`，否则 `BAD_HELPER`）。
- 退出：`EXIT (0x95)`（`regs==0, off==0, imm==0`）。
- 控制流：从 `pc = 0` 可达的子图中禁止存在有向环路（`LOOP_DETECTED`），且任何可达路径不可自然落出指令流末尾（`FALLTHROUGH_EXIT`）。

## 输出与错误码

验证通过（退出码 `0`）输出单行 JSON：
`{"ok":true,"sections":S,"progs":P,"maps":M,"insns":I,"raw_bytes":R,"digest":"<16位小写十六进制FNV1a-64>"}`

验证失败（退出码 `1`）输出单行 JSON：
`{"ok":false,"error":"<CODE>"}`

规范错误码：`IO_ERROR`, `BAD_HEADER`, `TRUNCATED`, `TRAILING_DATA`, `BAD_SECTION`, `BAD_CODEC`, `BAD_NAME`, `DUP_SECTION`, `BOMB_LIMIT`, `BAD_BITSTREAM`, `SIZE_MISMATCH`, `CRC_MISMATCH`, `BAD_MAP`, `BAD_INSN`, `BAD_REG`, `DIV_BY_ZERO`, `BAD_STACK`, `BAD_JUMP`, `BAD_HELPER`, `LOOP_DETECTED`, `FALLTHROUGH_EXIT`。
