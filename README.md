# wasmchk — 结构化字节码静态多态栈验证器与确定性沙箱执行器

`wasmchk` 是一个面向 WebAssembly 风格结构化栈式字节码的静态类型校验器与确定性沙箱解释器（C++17，无第三方依赖）。

## 构建与运行

```bash
make all      # 生成 ./wasmchk (-O2)
make bench    # 运行大规模字节码静态校验与沙箱执行基准测试
make asan     # 编译并运行 AddressSanitizer / UBSan 诊断
make test     # 运行基础单元测试
make clean
```

命令行接口：

```bash
./wasmchk verify <prog_file>
./wasmchk exec <prog_file> [fuel]
./wasmchk batch <batch_file>
./wasmchk bench
```

## 字节码文本格式与静态类型规范

程序文件由函数定义与指令组成（空行与 `#` 注释忽略），支持两种基本值类型 `i32` 与 `i64`（可选线性内存大小 `MEM <bytes>`，默认 65536 字节，小端序）：

```text
MEM 65536
FUNC main (param i32 i64) (result i64)
  LOCAL i32
  local.get 0
  ...
ENDFUNC
```

每个 `batch` 文件包含多个由 `CASE <name> <mode> [args...]` 分隔的测试用例（`mode` 为 `VERIFY` 或 `EXEC <fuel> <arg0> ...`），以 `ENDCASE` 结束。

### 支持的指令与静态类型规则（严格遵循 WebAssembly 结构化多态栈校验算法）

- **常量与局部变量**：
  - `i32.const <v>` (`-> i32`)，`i64.const <v>` (`-> i64`)
  - `local.get <idx>` (`-> T`)，`local.set <idx>` (`T ->`)，`local.tee <idx>` (`T -> T`)；越界索引静态报错。
- **栈操作与泛型选择**：
  - `drop` (`Any ->`)
  - `select` (`T T i32 -> T`)：弹出 `cond: i32` 及两个操作数 `t2, t1`；在多态栈中若其一为 `Unknown` 则推导为另一确定类型，若两者均为确定类型且不相等则静态报错。
- **算术与比较指令**：
  - `i32.add`, `i32.sub`, `i32.mul`, `i32.div_s`, `i32.div_u`, `i32.rem_s`, `i32.rem_u` (`i32 i32 -> i32`)
  - `i64.add`, `i64.sub`, `i64.mul`, `i64.div_s`, `i64.div_u`, `i64.rem_s`, `i64.rem_u` (`i64 i64 -> i64`)
  - `i32.eq`, `i32.lt_s`, `i32.gt_s` (`i32 i32 -> i32`)；`i64.eq`, `i64.lt_s` (`i64 i64 -> i32`)
  - `i64.extend_i32_s` (`i32 -> i64`)，`i32.wrap_i64` (`i64 -> i32`)
- **线性内存读写**（小端序，有效地址 `ea = uint64_t(uint32_t(base)) + uint64_t(offset)`）：
  - `i32.load <offset>` (`i32 -> i32`)，`i32.store <offset>` (`i32 i32 ->`)（4 字节）
  - `i64.load <offset>` (`i32 -> i64`)，`i64.store <offset>` (`i32 i64 ->`)（8 字节）
- **结构化控制流与多态栈**：
  - `block [(param ...)] [(result ...)]`：标签目标类型 = `result` 列表。
  - `loop [(param ...)] [(result ...)]`：标签目标类型 = `param` 列表（分支跳回循环体起点），但正常顺序落到 `end` 时必须满足 `result` 列表。
  - `if [(param ...)] [(result ...)]` ... `[else ...]` ... `end`：先消耗栈顶条件 `i32`，再校验入口 `param` 列表；标签目标类型 = `result` 列表。若缺少 `else`，要求 `param` 列表与 `result` 列表完全一致；若存在 `else`，遇到 `else` 时须先校验 `then` 分支结束栈匹配 `result`，再将当前控制帧重置回入口 `param` 且 `unreachable = false` 校验 `else` 分支。
  - `br <depth>`：校验栈顶匹配第 `depth` 层外围控制帧的 `label_types`，随后将当前帧标记为多态不可达态（`unreachable = true`）。
  - `br_if <depth>`：先消耗 `i32` 条件，校验并保留栈顶匹配目标帧 `label_types`（不进入不可达态）。
  - `br_table <d0> <d1> ... <d_default>`：先消耗 `i32` 索引；要求目标列表中所有深度 `d_i` 均有效、对应目标帧的 `label_types` 长度相同，且当前栈顶可同时匹配所有目标帧的 `label_types`（含多态栈下的类型一致性检查），随后标记当前帧为多态不可达态。
  - `return`：校验栈顶匹配函数 `result` 列表，随后标记当前帧为多态不可达态。
  - `unreachable`：将当前控制帧标记为多态不可达态（其后的指令在 `else`/`end` 前**仍须继续做静态类型检查**，不可直接跳过）。
  - `nop`：无操作。

### 沙箱运行时陷阱语义

1. 未通过静态类型校验的程序在 `exec` / `EXEC` 模式下必须直接拒绝执行，输出 `VERIFY_ERR <reason>`。
2. 静态校验通过后执行，若触发运行时错误必须精确输出对应陷阱（不得崩溃或触发未定义行为）：
   - 执行 `unreachable` 指令：`TRAP unreachable`
   - 整数除零或取模零：`TRAP div_by_zero`
   - 有符号整除溢出（`i32.div_s(INT32_MIN, -1)`、`i64.div_s(INT64_MIN, -1)`）：`TRAP int_overflow`；注意 `i32.rem_s(INT32_MIN, -1)` 与 `i64.rem_s(INT64_MIN, -1)` 按规范**不陷阱**，精确返回 `0`。
   - 线性内存越界（按 64 位无符号 `uint64_t(uint32_t(base)) + uint64_t(offset) + width > mem_size`，严防 32 位回绕）：`TRAP oob_memory`
   - 超出步数燃油限制：`TRAP out_of_fuel`
3. 正常返回输出：`OK <v0> [<v1> ...]`（无返回值输出 `OK`）。

## 输出约定

- `verify`：`VERIFY OK` 或 `VERIFY ERR <reason>`
- `batch`：每用例输出一行 `CASE <name> <result>`
- `bench`：`BENCH verified=<v> rejected=<r> executed=<e> checksum=<u64> elapsed_ms=<ms>`
