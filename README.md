# wasminterp

确定性 WebAssembly 1.0 核心子集二进制解码器、结构化控制流多态栈类型静态校验器与燃料计量沙箱虚拟机（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./wasminterp validate <mod.wasm>
./wasminterp run <mod.wasm> <export_func> <fuel_limit> [arg0 arg1 ...]
./wasminterp bench
```

## 支持的 WebAssembly 1.0 二进制子集

- **模块头与标准段**：魔数 `\0asm` + 版本 `1`；标准 Section ID：`1` Type（函数签名，值类型 `0x7F i32` / `0x7E i64`）、`3` Function、`5` Memory（64 KiB 页，支持下限与可选上限）、`7` Export（导出函数 `0x00` 与内存 `0x02`）、`10` Code（局部变量 + 函数体字节码）、`11` Data（主动线性内存初始化段，常偏移 `i32.const`）。
- **核心指令集**：
  - 控制流：`0x00 unreachable`、`0x01 nop`、`0x02 block`、`0x03 loop`、`0x04 if`、`0x05 else`、`0x0B end`、`0x0C br`、`0x0D br_if`、`0x0E br_table`、`0x0F return`、`0x10 call`、`0x1A drop`、`0x1B select`（块类型支持空 `0x40` 或单值 `0x7F`/`0x7E`）；
  - 局部变量：`0x20 local.get`、`0x21 local.set`、`0x22 local.tee`；
  - 线性内存（小端序，边界严格按 `addr + offset + width <= mem_bytes` 且无 32/64 位溢出）：`0x28 i32.load`、`0x29 i64.load`、`0x2C i32.load8_s`、`0x2D i32.load8_u`、`0x36 i32.store`、`0x37 i64.store`、`0x3A i32.store8`、`0x3F memory.size`、`0x40 memory.grow`；
  - 常量与运算：`0x41 i32.const`、`0x42 i64.const`、`0x45..0x4F` i32 比较、`0x50..0x5A` i64 比较、`0x6A..0x78` i32 算术位运算（`add/sub/mul/div_s/div_u/rem_s/rem_u/and/or/xor/shl/shr_s/shr_u`）、`0x7C..0x8A` i64 算术位运算、`0xA7 i32.wrap_i64`、`0xAC i64.extend_i32_s`、`0xAD i64.extend_i32_u`。
- **静态校验与运行期陷阱**：
  - 静态校验拦截：非法魔数/版本、截断 LEB128/越界段长、未知操作码、类型/栈高不匹配（含 `unreachable`/`br`/`return` 后多态栈处理）、非法跳转深度、未定义函数或局部变量下标、缺少闭合 `end`、非法 `else`；
  - 运行期陷阱（退出码 `0` 并输出 `{"ok":false,"trap":"<CODE>","fuel_used":U}`）：`UNREACHABLE`、`DIV_BY_ZERO`、`INT_OVERFLOW`（`INT32_MIN / -1` 与 `INT64_MIN / -1`）、`MEM_OOB`、`CALL_STACK_EXHAUSTED`（深度 `> 256`）、`OUT_OF_FUEL`（每条执行指令扣减 1 点燃料）；
  - 正常返回输出 `{"ok":true,"results":[...],"fuel_used":U,"mem_pages":P}`；
  - `validate` 合法输出 `{"valid":true,"funcs":F,"exports":E,"mem_pages":P}`，非法输出 `{"valid":false,"error":"<REASON>"}`（退出码 `0`）；缺失文件或参数不匹配输出 `{"error":"INVALID"}` 退出码 `1`，CLI 参数错误退出码 `2`。

## 性能与质量要求

- `./wasminterp bench`：运行 4 组完整二进制 WebAssembly 模块（循环素数筛、递归记忆化斐波那契/阶乘和、线性内存原地归并排序 2048 整数、死循环 `OUT_OF_FUEL` 精确燃料截断），总执行指令 `>= 5,000,000`，要求 `ok == true`、`exact_verified == true`、`instructions >= 5000000`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
