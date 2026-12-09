# wasmchk

WebAssembly 二进制模块（核心子集 + `"zdata"` 压缩自定义数据节）规范校验与流式对抗解码工具（C11，无第三方依赖）。

## 命令入口

```bash
make all
./wasmchk verify <module.wasm>
./wasmchk bench
make test
make asan
```

## 模块格式与对抗校验规范

### 1. 文件头与严格规范无符号 32 位 LEB128

- **8 字节固定文件头**：前 4 字节必须为 `\x00asm`，后 4 字节为小端 `uint32` 版本号 `1`。
  - 文件不足 8 字节 → `TRUNCATED`；魔数不符 → `BAD_MAGIC`；版本号不等于 `1` → `BAD_VERSION`。
- **无符号 32 位 LEB128 编码规则**（适用于所有节长度、计数、索引与大小字段）：
  - 最多读取 5 字节；若编码中途文件/节耗尽或第 5 字节最高位仍为 1 或第 5 字节 `> 0x0F`（32 位溢出）→ `BAD_LEB128`；
  - **最短规范编码**：若编码占用超过 1 字节，则最后一个字节不得为 `0x00`（禁止如 `80 00` 冗余填充编码）→ `NON_CANONICAL`。

### 2. 节头与标准节顺序

文件头之后为连续节，每节由 `1B section_id` + `u32 LEB128 section_size` + `section_size` 字节载荷组成（文件在读取节头或载荷中途结束 → `TRUNCATED`）：
- 支持的节 ID：`0`（Custom）、`1`（Type）、`3`（Function）、`5`（Memory）、`7`（Export）、`10`（Code）；其他节 ID → `BAD_SECTION`；
- 非 `0` 标准节的 ID 在全模块内必须**严格递增**（既不可乱序也不可重复出现同一标准节 ID），违反 → `BAD_SECTION_ORDER`；Custom 节（`id == 0`）可出现在任意位置并可出现多次；
- 每节载荷解析完毕必须恰好消耗完 `section_size` 字节（残留或多读 → `BAD_SECTION`）。

### 3. 各标准节与跨节索引校验

- **Type 节（`id=1`）**：`type_count`（`<= 65536`）项，每项以 `0x60` 开头，随后 `param_count` 个值类型与 `result_count` 个值类型（合法值类型仅限 `0x7F` i32、`0x7E` i64、`0x7D` f32、`0x7C` f64）；违反 → `BAD_TYPE`。
- **Function 节（`id=3`）**：`func_count`（`<= 65536`）个 `type_idx`，每项必须满足 `type_idx < type_count`，否则 → `BAD_INDEX`。
- **Memory 节（`id=5`）**：`mem_count` 必须 `<= 1`；若为 `1`，后跟 `flags`（`0x00` 仅含 `min`，`0x01` 含 `min` 与 `max`），且须满足 `min <= 65536`，当 `flags == 0x01` 时还须满足 `min <= max <= 65536`；任一违反 → `BAD_LIMITS`。
- **Export 节（`id=7`）**：`exp_count`（`<= 65536`）项，每项为 `name_len` + `name` + `kind` + `idx`：
  - `name_len` 须在 `1..255` 且 `name` 为严格合法 RFC 3629 UTF-8，`kind` 仅允许 `0x00`（函数）或 `0x02`（内存），否则 → `BAD_EXPORT`；
  - 同一模块中所有导出名必须互不相同（区分大小写字节精确比较），重复 → `DUPLICATE_EXPORT`；
  - `kind == 0x00` 须满足 `idx < func_count`；`kind == 0x02` 须满足 `idx < mem_count`；越界 → `BAD_INDEX`。
- **Code 节（`id=10`）**：`body_count` 必须等于 `func_count`（若模块结束时 `func_count > 0` 而缺失 Code 节，或 `body_count != func_count` → `FUNC_BODY_MISMATCH`）；每项为 `body_size`（须 `>= 2` 且 `<= 4,194,304`）+ `body_size` 字节函数体：函数体以 `local_decl_count` 组 `(count:u32, valtype:u8)` 开头，剩余指令序列须至少 1 字节且末字节为 `0x0B`（`end`），任一不符 → `BAD_CODE`。

### 4. Custom 节（`id=0`）与 `"zdata"` 压缩数据节

每条 Custom 节载荷以 `name_len`（`1..255`）+ 严格合法 RFC 3629 UTF-8 节名开头（非法 → `BAD_SECTION`）：
- 若节名为 `"zdata"`，紧跟 12 字节小端头 `[raw_len:u32][comp_len:u32][crc32:u32]` 与 `comp_len` 字节 LZ77 令牌流（须恰好到达该节末尾，否则 → `BAD_BITSTREAM`）：
  - 单节 `raw_len > 4,194,304`（4 MiB）、全模块所有 `"zdata"` 累计 `raw_len > 67,108,864`（64 MiB）或单节 `comp_len > 8,388,608`（8 MiB）→ `BOMB_LIMIT`；
  - LZ77 令牌流：`tag < 0x80` 拷贝 `lit = tag + 1`（`1..128`）字节字面量；`tag >= 0x80` 读取 2B 大端 `dist`（须满足 `1 <= dist <= 32768` 且 `dist <= out_pos`）回溯拷贝 `mlen = (tag & 0x7F) + 3`（`3..130`）字节（支持 `dist < mlen` 重叠拷贝）；任何输入不足、输出超 `raw_len`、非法 `dist`、结束时 `out_pos != raw_len` 或输入有残余字节 → `BAD_BITSTREAM`；
  - 解压后原始字节的标准 IEEE CRC32 与 `crc32` 不符 → `BAD_CRC`。
- 其余自定义节检查节名合法后跳过载荷。

## 输出格式

- 成功（退出码 `0`）：`{"ok":true,"types":T,"funcs":F,"exports":E,"zdata_bytes":Z,"digest":"16hex"}`
  - `digest` 为 64-bit FNV-1a（初始 `0xcbf29ce484222325ULL`，乘子 `0x100000001b3ULL`），依次喂入：8B 文件头；按节出现顺序，对非 `"zdata"` 节喂入 `section_id` 单字节 + 该节原始载荷字节，对 `"zdata"` 节喂入 `section_id` 单字节 + 解压后的 `raw_len` 字节原始数据。
- 失败（退出码 `1`）：`{"ok":false,"error":"<CODE>"}`。

## Benchmark

`./wasmchk bench` 在临时文件生成并流式校验包含 32 MiB（`>= 33,554,432` 字节解压数据）混合 `"zdata"` 节与标准节的 `.wasm` 模块，输出 JSON 含 `ok`、`types`、`funcs`、`exports`、`zdata_bytes`、`digest`、`seconds`、`mib_per_sec`。标准目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
