# ebpfver

内核字节码（eBPF 风格）静态安全验证器与抽象解释引擎（纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./ebpfver check <prog.ebpf>
./ebpfver bench
```

## 寄存器模型与初始状态

- 共 11 个 64 位寄存器 `R0..R10` 与 512 字节栈帧 `[-512, 0)`：
  - `R1`：`PTR_TO_PKT`，初始偏移区间 `[0, 0]`，初始已验证报文安全长度 `pkt_range = 0`；
  - `R2`：`PTR_TO_PKT_END`，指向报文末尾的只读界标指针；
  - `R10`：`PTR_TO_STACK`，偏移 `[0, 0]` 的只读栈帧指针（禁止写入修改）；
  - `R0`、`R3..R9`：初始为 `NOT_INIT`（未初始化）。
- 标量寄存器须同步维护有符号 64 位区间 `[smin, smax]`、无符号 64 位区间 `[umin, umax]` 与按位已知比特状态 `tnum(value, mask)` 并在运算与分支后互相精化。

## 指令集契约（`prog.ebpf`）

忽略空行与 `#` 注释，有效指令按 `0..N-1` 顺序编号：

- 移动与算术位运算：
  - `MOV_IMM <dst> <imm64>`、`MOV_REG <dst> <src>`
  - `ADD_IMM <dst> <imm64>`、`ADD_REG <dst> <src>`、`SUB_IMM <dst> <imm64>`、`SUB_REG <dst> <src>`（允许 `PTR ± SCALAR`，禁止 `PTR + PTR`、`SCALAR - PTR`、`PTR - PTR`）
  - `MUL_IMM/MUL_REG`、`DIV_IMM/DIV_REG`（无符号除）、`MOD_IMM/MOD_REG`（无符号取模）、`AND_IMM/AND_REG`、`OR_IMM/OR_REG`、`XOR_IMM/XOR_REG`、`LSH_IMM/LSH_REG`、`RSH_IMM/RSH_REG`（逻辑右移）、`ARSH_IMM/ARSH_REG`（算术右移）（以上仅允许 `SCALAR`）
- 内存读写（`width` ∈ `{1, 2, 4, 8}`）：
  - `LDX <width> <dst> <base> <off>`：从 `PTR_TO_STACK` 或 `PTR_TO_PKT` 读取 `width` 字节至 `dst`（按宽度收窄无符号边界；若为 8 字节对齐定值栈槽精确溢出/回填须保留标量/指针属性）
  - `STX <width> <base> <off> <src>`：将 `src` 写入 `PTR_TO_STACK`（按字节标记栈初始化）或 `PTR_TO_PKT`（仅允许写入 `SCALAR`，禁止写入指针）
- 控制流：
  - `JMP <target_pc>`
  - `JCC_IMM <cond> <lhs> <imm64> <target_pc>`、`JCC_REG <cond> <lhs> <rhs> <target_pc>`（`cond` ∈ `{EQ, NE, LT, LE, GT, GE, SLT, SLE, SGT, SGE}`）
  - 当条件分支比较 `PTR_TO_PKT` 与 `PTR_TO_PKT_END` 时，在满足 `pkt_ptr <= pkt_end` 的分支上须将 `pkt_range` 提升至不低于该指针偏移下界（前提下界 `>= 0`）。
  - `EXIT`：要求 `R0` 已初始化且为 `SCALAR`。

## 安全错误码与输出协议

`./ebpfver check <prog.ebpf>` 输出单行 JSON：

- 校验通过（退出码 `0`）：`{"ok":true,"insns":N,"states_visited":V,"states_pruned":P,"max_pkt_range":R}`
- 校验拦截（退出码 `0`，以区分语法/IO非法）：`{"ok":false,"error":"<CODE>","pc":PC}`
  - 错误码集合：`LOOP_DETECTED`、`BAD_JUMP`、`FALLTHROUGH`、`UNINIT_REG`、`RO_REG`、`UNINIT_STACK`、`STACK_OOB`、`PKT_OOB`、`INVALID_MEM_ACCESS`、`INVALID_PTR_ARITH`、`DIV_ZERO`、`SHIFT_OOB`、`PTR_LEAK`、`UNINIT_EXIT`
- 输入文件缺失、空程序或语法非法退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./ebpfver bench`：校验 40 个大型菱形分支与动态包解析程序（25 个合法、15 个含深层隐蔽漏洞，总计 `>= 60,000` 条指令），要求 `ok == true`、`programs == 40`、`accepted == 25`、`rejected == 15`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。

## 实现要点

- **CFG 结构检查**：先做确定性结构校验（越界/负跳转 → `BAD_JUMP`，末条非终止指令 → `FALLTHROUGH`），再对可达子图做迭代式 DFS 染色，任意回边 → `LOOP_DETECTED`；
- **DAG 式抽象解释**：环路排除后 CFG 为 DAG，按反后序拓扑序一次扫描，每个合并点只保留一份 join 后的状态。菱形分支因此是 `O(1)` 状态/汇合点，而不是 `2^深度` 路径枚举；`states_pruned` 统计被分支条件直接判空而剪掉的边；
- **数值域**：标量同时维护有符号区间、无符号区间与 `tnum` 已知位；`AND/OR/XOR/LSH/RSH/ARSH/ADD/SUB/MUL` 均做区间与已知位双向精化，比较分支按无符号/有符号分别在两臂收窄；
- **报文安全**：`pkt_range` 表示已验证的安全报文长度，仅在「包指针 ≤ 包尾」的成立边上抬升到该指针偏移下界（前提 `>= 0`），因此守卫后的访问可放行，缺失守卫的访问必被 `PKT_OOB` 拦截；
- **栈**：按字节记录初始化位；8 字节对齐定值栈槽额外保存标量/指针精确来源（spill/reload 可精确恢复），部分覆盖会清除槽来源并保留指针污染位，避免把指针按标量重新装载后写回报文；
- **指针**：`PTR ± SCALAR` 合法，`PTR+PTR`/`SCALAR-PTR`/`PTR-PTR` → `INVALID_PTR_ARITH`；偏移 64 位回绕同样判为非法指针运算；`R2`、`R10` 只读，任何写目标命中它们 → `RO_REG`；
- **内存**：基址必须是 `PTR_TO_STACK`/`PTR_TO_PKT`，标量或未知指针基址 → `INVALID_MEM_ACCESS`；栈区间须整体落在 `[-512, 0)`，报文区间须整体落在 `[0, pkt_range)`；
- **算术**：除/模前检查除数的无符号区间是否含 0（`DIV_ZERO`），移位前检查移位量区间上界 `< 64`（`SHIFT_OOB`）；
- **返回值**：`EXIT` 要求 `R0` 已初始化且为标量，`R0` 为任意指针类（栈、报文、包尾、未知）→ `PTR_LEAK`，未初始化 → `UNINIT_EXIT`。

`bench` 生成的程序包含一条 40 层「包指针 + 常量 ≤ 包尾」的守卫前缀，把 `pkt_range` 抬到 512，其后是大量守卫加载菱形、spill 菱形与组合菱形，总计约 6.4 万条指令。15 个恶意程序分别在守卫前缀之后、且包字节条件分支的隐蔽臂内植入一类漏洞（环路、越界跳转、穿透、未初始化寄存器/栈、只读寄存器写、栈/报文越界、非法基址、非法指针运算、除零、移位越界、指针泄露、未初始化退出），每条都还带着全部 40 层守卫，因此只做前缀扫描的工具无法识别。`bench` 会逐条核对错误码是否与预期一致，任何误报、漏报或错误码不匹配都会使 `ok` 为 `false`。
