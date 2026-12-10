# ssaprop — 零依赖 SSA 稀疏条件常量传播（SCCP）、死分支裁剪与 DCE 优化器

## 概览

`ssaprop` 是纯 C++17 实现的零外部依赖静态单赋值（SSA）中间码优化与解释校验工具，实现联合控制流可达性与三值格（Top / Const / Bottom）的稀疏条件常量传播（Wegman–Zadeck SCCP）、恒等吸收折叠、不可达基本块裁剪与活性死代码消除（DCE）。

## 构建与运行

```bash
make all
./ssaprop opt <in.ir> <out.ir>
./ssaprop run <in.ir> [arg0 arg1 ...]
./ssaprop bench
make test
make asan
```

## SSA IR 文本格式

每个 `.ir` 文件定义一个函数（忽略空行和 `#` 注释），数值均为 64 位有符号二补码整数（算术溢出按 64 位无符号二补码回绕定义，无 UB）：

1. 函数头（首条非注释行，必须恰好出现一次）：
   `FUNC <name> [p0 p1 ...]`（参数名以 `%` 开头，彼此不重复）。
2. 基本块：
   - 块头：`BLOCK <label>:`（首个基本块即为入口块，块标签不得重复）；
   - 每个基本块内，所有 `phi` 指令必须出现在其他指令之前，最后一条指令必须且只能是一条终结指令（`jmp`、`br` 或 `ret`）。
3. 指令集（SSA 虚拟寄存器 `%name` 全局仅可定义一次，操作数可为 `%reg` 或 64 位有符号十进制字面量）：
   - `%dst = const <int64>`
   - `%dst = copy <val>`
   - `%dst = phi <label1>:<val1> <label2>:<val2> ...`（至少 1 项，标签须为合法块名且不重复）
   - 二元运算 `%dst = <op> <lhs> <rhs>`：
     - `add`, `sub`, `mul`, `sdiv`, `srem`, `and`, `or`, `xor`, `eq`, `ne`, `lt`, `le`, `gt`, `ge`（比较成立得 `1` 否则 `0`；`sdiv`/`srem` 当除数为 `0` 时触发运行期陷阱报错；`INT64_MIN / -1` 结果定义为 `INT64_MIN`，`INT64_MIN % -1` 为 `0`）；
   - 副作用指令：`store <addr_val> <val>`（向全局内存日志追加一条 `(addr, val)` 写入记录，**严禁被死代码消除删掉**！）；
   - 终结指令：
     - `jmp <label>`
     - `br <cond_val> <true_label> <false_label>`（`cond != 0` 跳 `true_label`，否则跳 `false_label`）
     - `ret <val>`

## 命令行协议

1. `./ssaprop opt <in.ir> <out.ir>`：
   - 校验并解析 `<in.ir>`，执行完整 **SCCP（联合 CFG 可达边 + 三值格迭代）** + **代数吸收律**（`mul x 0 -> 0`, `and x 0 -> 0`, `or x -1 -> -1`, `sub x x -> 0`, `xor x x -> 0`, `eq x x -> 1`, `ne x x -> 0`, `le x x -> 1`, `ge x x -> 1`, `lt x x -> 0`, `gt x x -> 0`）+ **不可达块删除与单前驱/无效前驱 `phi` 裁剪** + **从 `ret`/`store`/可达分支反向活性追踪的死代码消除（DCE）**（注意：`sdiv`/`srem` 若除数可能为 `0` 且不在常量非零集合中，为保留潜在除零陷阱语义不得被 DCE 静默删除，或者除数为非零常量时视为纯指令可安全折叠/消除）；
   - 将优化后的合法 SSA IR 写入 `<out.ir>`（保证重新解析并通过全部 SSA 静态校验！），退出码 `0` 输出单行 JSON：
     `{"op":"opt","ok":true,"blocks_before":B0,"blocks_after":B1,"insts_before":I0,"insts_after":I1,"folded_consts":F,"removed_blocks":RB,"removed_insts":RI}`；
   - 非法 IR（缺 `FUNC`、无基本块、重复定义 SSA 寄存器、未定义寄存器、跳转至未知块、块缺终结指令或块中间出现终结指令、`phi` 位于非块首或引用不存在块等）退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。
2. `./ssaprop run <in.ir> [arg0 arg1 ...]`：
   - 按给定 64 位整数参数（数量须与 `FUNC` 声明一致，最多执行 `2000000` 步防死循环）解释执行 `<in.ir>`；
   - 正常返回时退出码 `0` 输出：
     `{"op":"run","ok":true,"return":V,"steps":S,"stores":K,"store_hash":"<16位小写十六进制>"}`；
   - 除零或步数超限退出码 `1` 输出 `{"ok":false,"error":"TRAP"}`；非法 IR 或参数个数/格式错退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。
3. `./ssaprop bench`：
   - 构造 `60` 个包含多层条件汇合、循环回边常量、不可达死分支、恒等吸收与死计算链的大型 SSA 函数（总计 `>= 60000` 条指令），逐一执行优化并用内置解释器在多组运行期参数下验证优化前后 `return` 与 `store_hash` 100% 逐位一致；
   - 输出单行 JSON：
     `{"ok":true,"functions":60,"insts_before":...,"insts_after":...,"reduction_ratio":...,"equiv_checks":180,"checksum":"...","seconds":...,"peak_rss_bytes":...}`。
   - 验收要求：`ok == true`、`functions == 60`、`insts_before >= 60000`、`reduction_ratio >= 0.60`、`equiv_checks == 180`、`seconds <= 0.40`、峰值 RSS `<= 48 MiB`。
