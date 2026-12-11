# rv32trace

零外部依赖 RISC-V RV32IM 安全沙箱仿真、页级 RWX 权限隔离与动态执行取证内核（C++17，标准库实现）。

## 构建与运行

```bash
make all
make test
make asan
./rv32trace run <image.img>
./rv32trace bench
```

## 镜像加载格式（`<image.img>`）

纯文本镜像指令文件（忽略空行与 `#` 注释行，十六进制整数支持 `0x` 前缀，十进制为非负整数）：

- `ENTRY <addr>`：设置初始程序计数器 `pc`（须 4 字节对齐且位于已映射页内）；
- `MAX_STEPS <n>`：最大执行指令步数上限（`1 <= n <= 5000000`）；
- `REG <idx> <val>`：可选设置初始通用寄存器 `x[idx]`（`1 <= idx <= 31`，忽略或拒绝 `idx == 0` 越界则报错）；
- `PAGE <base_addr> <perm>`：映射一个 4096 字节（`0x1000`）页，`<base_addr>` 须 4096 字节对齐且不重复，`<perm>` 为 `R`、`W`、`X` 的非空组合（如 `RX`、`RW`、`R`、`RWX`）；
- `WORD <addr> <u32>`：按小端将 32 位机器字写入已映射页内（`addr` 须 4 字节对齐且 4 字节均在已映射页内）；
- `BYTE <addr> <u8>`：将单字节写入已映射页内（`0 <= u8 <= 255`）。

缺失文件、缺少 `ENTRY`/`MAX_STEPS`、重复或未对齐页地址、向未映射地址写初始镜像、非法指令关键字或多余调用参数均须返回退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

## 仿真与安全取证规范

1. **指令集（标准 RV32I + RV32M，32 位小端编码）**：
   - `x0` 恒为 `0`，对 `x0` 的任何写回必须静默丢弃；
   - 完整实现：`LUI`、`AUIPC`、`JAL`、`JALR`（目标地址清零最低位 `~1u`）、`BEQ`/`BNE`/`BLT`/`BGE`/`BLTU`/`BGEU`、`LB`/`LH`/`LW`/`LBU`/`LHU`/`SB`/`SH`/`SW`、`ADDI`/`SLTI`/`SLTIU`/`XORI`/`ORI`/`ANDI`/`SLLI`/`SRLI`/`SRAI`、`ADD`/`SUB`/`SLL`/`SLT`/`SLTU`/`XOR`/`SRL`/`SRA`/`OR`/`AND`；
   - 完整实现 M 扩展：`MUL`、`MULH`、`MULHSU`、`MULHU`、`DIV`、`DIVU`、`REM`、`REMU`，严格遵守 RISC-V 除零与溢出定义：
     - `DIV(x, 0) = -1`（`0xFFFFFFFF`）、`DIVU(x, 0) = 0xFFFFFFFF`、`REM(x, 0) = x`、`REMU(x, 0) = x`；
     - `DIV(0x80000000, -1) = 0x80000000`、`REM(0x80000000, -1) = 0`（严禁触发宿主机除零或溢出崩溃）。
2. **页级 RWX 隔离与精确陷阱（Trap）**：
   - 取指前校验 `pc` 4 字节对齐且所在页已映射并具备 `X` 权限，否则停机报 `MISALIGNED` 或 `EXEC_FAULT`；
   - 访存指令按宽度校验对齐（半字 2 字节对齐、字 4 字节对齐）与目标地址全部字节所在页的 `R`（读）或 `W`（写）权限，违规停机报 `MISALIGNED`、`READ_FAULT` 或 `WRITE_FAULT` 且不得修改目标寄存器或内存；
   - 未知操作码停机报 `ILLEGAL_INSN`；达到 `MAX_STEPS` 仍未退出停机报 `STEP_LIMIT`。
3. **沙箱系统调用（`ECALL`）**：
   - `a7 (x17) == 1`：将 `a0 (x10) & 0xFF` 作为字节追加到沙箱输出缓冲；
   - `a7 (x17) == 93`：正常停机，`trap` 为 `"HALT"`，`exit_code` 为有符号 32 位 `a0`；
   - 其它 `a7` 值停机报 `ILLEGAL_ECALL`。
4. **输出协议（`./rv32trace run <image.img>`）**：
   - 退出码 `0` 输出单行 JSON：`{"op":"run","ok":true,"trap":"HALT|EXEC_FAULT|READ_FAULT|WRITE_FAULT|MISALIGNED|ILLEGAL_INSN|ILLEGAL_ECALL|STEP_LIMIT","exit_code":E,"steps":S,"pc":PC,"a0":A0,"regs":[r0..r31],"stdout_hex":"...","trace_hash":"<16hex>"}`（其中 `regs` 为 32 个无符号 32 位整数，`trace_hash` 为每条成功执行指令 `(pc, insn)` 序列的 64 位 FNV-1a 十六进制摘要）。

## 性能基准（`./rv32trace bench`）

依次运行涵盖冒泡/归并排序与栈帧调用、RV32M 除零/溢出/高位乘法全边界、非对齐与 NX 写代码页攻击拦截在内的 6 段内置二进制载荷，累计仿真 `>= 500,000` 条指令并校验全部寄存器/输出/陷阱不变量，输出单行 JSON：

```json
{"op":"bench","ok":true,"payloads":6,"total_steps":520000,"invariants_ok":true,"checksum":"...","seconds":0.04,"peak_rss_bytes":8000000}
```

要求 `ok == true`、`total_steps >= 500000`、`invariants_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`，`make test` 与 `make asan` 零告警。
