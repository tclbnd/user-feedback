# vlgparse — 零依赖模块级可综合 Verilog RTL 静态检查与周期精确仿真引擎

## 概览

`vlgparse` 是纯 C++17 实现的零外部依赖模块级可综合 Verilog 子集静态综合检查与周期精确仿真引擎，支持位宽 `1..64` 位无符号逻辑向量、连续赋值、组合过程块、时钟边沿时序过程块（含异步高有效复位）、阻塞/非阻塞双阶段并发语义，以及组合环路、隐式锁存器与多驱动冲突静态诊断。

## 构建与运行

```bash
make all
./vlgparse lint <module.v>
./vlgparse sim <module.v> <stim.txt>
./vlgparse bench
make test
make asan
```

## 支持的可综合 Verilog 子集（`<module.v>`）

支持 `//` 行注释与 `/* ... */` 块注释，每文件定义单个模块 `module <name>(<port_list>); ... endmodule`：

1. **信号与常量声明**：
   - `input [hi:lo] a, b;`、`output [hi:lo] y;`、`output reg [hi:lo] q;`、`wire [hi:lo] w;`、`reg [hi:lo] r;`（省略 `[hi:lo]` 默认 1 位 `[0:0]`；支持 `1 <= hi - lo + 1 <= 64` 且要求 `lo == 0`）；
   - `localparam NAME = <const>;`（编译期无符号 64 位整数常量）；
   - 端口名须与模块头端口列表一致，禁止重复声明或使用未声明信号。
2. **表达式与运算符（按无符号 64 位精度求值并按目标位宽截断）**：
   - 字面量：十进制整数或 Verilog 进制字面量 `<width>'b<bin>`、`<width>'h<hex>`、`<width>'d<dec>`（允许下划线 `_` 分隔符）；
   - 信号引用、单比特索引 `sig[idx]`、常量范围切片 `sig[hi:lo]`（`hi >= lo >= 0` 且不超位宽）、位拼接 `{e1, e2, ...}`（按从高位到低位拼接各子表达式位宽）；
   - 一元运算：`~`（按位取反，按操作数位宽掩码）、`!`（逻辑非）、`&` / `|` / `^`（一元归约与/或/异或）；
   - 二元运算（标准优先级）：`*`、`+` `-`、`<<` `>>`、`<` `<=` `>` `>=`、`==` `!=`、`&`、`^`、`|`、`&&`、`||`、三元 `cond ? a : b`。
3. **赋值与过程块**：
   - 连续赋值：`assign lhs = expr;`（左值须为 `wire` 或非 `reg` 输出，禁止驱动 `input`）；
   - 组合过程块：`always @(*)` 或 `always @*`（内部须使用阻塞赋值 `=`，支持 `begin ... end`、`if (...) ... else ...`、`case (expr) <val>: ... default: ... endcase`）；
   - 时序过程块：`always @(posedge clk)` 或 `always @(posedge clk or posedge rst)`（内部须使用非阻塞赋值 `<=`；同一时钟沿下所有右侧表达式均基于本拍更新前的旧寄存器值求值，随后统一提交全部新值；当灵敏列表含 `posedge rst` 且当前激励 `rst == 1` 时优先执行复位路径）。

## 静态可综合规则与错误码

静态检查在 `lint` 与 `sim` 执行前强制运行，遇到违规退出码 `1` 并向 `stdout` 输出单行 JSON：

- `{"ok":false,"error":"MULTI_DRIVER"}`：同一信号被多个 `assign` 语句或多个 `always` 过程块驱动；
- `{"ok":false,"error":"COMB_LOOP"}`：连续赋值与组合 `always @(*)` 构成的信号依赖图存在有向环（含自环）；
- `{"ok":false,"error":"INFERRED_LATCH"}`：组合 `always @(*)` 块中存在某条控制流路径（如 `if` 缺 `else`、`case` 缺 `default` 或某分支漏赋值）未对块内驱动的寄存器赋值；
- `{"ok":false,"error":"INVALID"}`：文件缺失、语法非法、未声明信号、对 `input` 赋值、在组合块用 `<=` 或在时序块用 `=`、非法位切片越界、非法激励或多余命令行参数。

## 激励文件（`<stim.txt>`）与命令输出协议

1. `./vlgparse lint <module.v>`：
   - 静态检查通过退出码 `0` 输出：
     `{"op":"lint","ok":true,"module":"<name>","inputs":I,"outputs":O,"regs":R,"wires":W}`
2. `./vlgparse sim <module.v> <stim.txt>`：
   - `<stim.txt>` 忽略空行与 `#` 注释：首条有效行为 `PORTS <in1> <in2> ...`（声明激励列对应的输入端口名，不含 `clk`，可含 `rst`）；后续每行为一个时钟周期的输入整数值（支持十进制或 `0x...` 十六进制）；未在 `PORTS` 列出的输入端口默认为 `0`；
   - 所有寄存器初始值为 `0`；每个周期：先施加本周期输入向量 -> 执行本拍所有时序块（检测 `posedge clk` 及异步 `rst == 1`）并统一提交非阻塞赋值 -> 按拓扑序求值全部组合逻辑至稳态 -> 记录所有 `output` 端口（按端口名升序排列）的本拍无符号整数值；
   - 成功退出码 `0` 输出单行 JSON：
     `{"op":"sim","ok":true,"cycles":C,"outputs":["out1",...],"trace":[[...],...],"final":{"out1":v,...},"checksum":"<16位小写hex>"}`
     （`trace` 长度等于 `C`，第 `t` 项按 `outputs` 顺序记录第 `t` 周期输出值）。
3. `./vlgparse bench`：
   - 对内置包含 32 位流水线 ALU、16 位 LFSR/CRC 校验器与 4 状态 FSM 的可综合模块执行 `20000` 个周期仿真，逐周期与独立行为模型比对零偏差，并额外验证 `6` 类静态违规（2 个组合环、2 个隐式锁存器、2 个多驱动）全部返回正确错误码；
   - 退出码 `0` 输出单行 JSON：
     `{"ok":true,"cycles":20000,"mismatches":0,"rules_caught":6,"checksum":"<16位小写hex>","seconds":S,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`cycles == 20000`、`mismatches == 0`、`rules_caught == 6`、`seconds <= 0.40`、峰值 RSS `<= 48 MiB`。
