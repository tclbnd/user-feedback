# regalloc

C++17 工具，用于核对三地址中间码从虚拟寄存器降级到物理寄存器和栈槽后的行为。
依赖 C++17 编译器、make 与 Python 3。运行期无需第三方库，峰值内存从系统读取。
`make all` 构建发布版。 `make test` 跑小规模单测。 `make asan` 跑 ASan 与 UBSan。

## CLI

- `./regalloc run <prog.ir> --k <num_regs> [--emit]` 分配并分别解释执行原始与物理 IR。
- `./regalloc bench` 生成并运行 200 个带四层循环、调用和密集移动的函数。K 从 4 到 8 各 40 个。
- 退出码 0 表示通过，1 表示分配结果与语义或验收要求不符，2 表示输入或执行错误。

## 源 IR

每行一条指令或声明，空白分隔字段，`#` 引入行内注释。寄存器名和块名区分大小写。
虚拟寄存器名以小写字母或下划线开头，后续可用字母、数字、下划线，可重复定义。
物理寄存器必须写成 `R0..R{K-1}`，K 支持 1 到 32，源 IR 可以直接读写物理寄存器。
块名用字母或下划线开头，后续可用字母、数字、下划线。第一个块为入口。
`INPUT r imm` 在首个块前声明入参的初值，每个寄存器只声明一次，执行开始时同时生效。
`BLOCK label` 定义基本块。每个块显式以 `JMP label`、`BR cond yes no` 或 `RET src` 结束。
条件分支在 cond 非零时走 yes。布局无需按控制流排序，允许前向跳转、回边与重复后继。
`CONST dst imm` 写常量。 `MOV dst src` 复制一个完整机器字。 `PRINT src` 追加一个输出字。
`ADD SUB MUL XOR AND OR SHL SHR ULT` 统一接收 `dst lhs rhs`，读取两个操作数后写回。
机器字为 64 位。算术按模 2 的 64 次方回绕，移位距离取低六位，右移补零，ULT 作无符号比较。
立即数支持十进制、带 0x 的十六进制及最小至负 2 的 63 次方的负数。
`CALL mask` 从 R0 取实参，将确定性调用结果写入 R0，并使掩码置位的其他物理寄存器失效。
掩码的第 i 位对应 Ri，禁止设置寄存器文件外的位。R0 总会被返回值更新，未置位的其余寄存器保持原值。
调用返回字由下述运算得出。t 是 (R0 XOR (R0 SHR 27)) 乘以 0x9e3779b97f4a7c15，按机器字截断。返回 t XOR (t SHR 31)。
运行路径上读未定义寄存器、失效寄存器或未初始化栈槽时出错。每次解释上限一百万条指令。
若某条指令及其必须保留的物理活值超出寄存器文件容量，报告压力错误。

## 分配结果

入口仍活跃的寄存器值视为同时存在。已经失活的入口绑定可省略。
每个被溢出的虚拟寄存器有各自的栈槽 S0、S1 等，贯穿该次分配。
左值定义后 `STORE src slot`，读取前 `LOAD dst slot`。溢出的入口绑定直接初始化相应栈槽。
生成的短临时量用于相邻的加载、原指令和存储。物理 IR 只保留物理寄存器与栈槽。
分配结束时检查着色与预着色约束。两个解释执行的输出序列及返回字须完全相同。

## Output

标准输出为单行 JSON。run 报告 `ok`、`k`、`equivalent`、`conflict_free`。
`original` 与 `allocated` 各有 `outputs` 数组与 `return`，均为完整无符号十进制机器字。
如物理解释中途出错，`allocated` 为 null，并在标准错误给出诊断。
`instructions_before` 与 `instructions_after` 只统计指令，不计基本块名及入口声明。
`moves_before` 与 `moves_removed` 按静态指令统计。 `move_removal_rate` 为消除比例，范围 0 到 1。
`spills` 为不同栈槽总数。 `spill_rounds` 为发生改写的轮数。 `loads` 和 `stores` 统计生成的指令。
`--emit` 追加 `rewritten_ir`、`allocated_ir` 和 `colors`，颜色为物理寄存器的数字索引。
改写 IR 位于最终着色之前。实际清除的 MOV 在改写 IR 中仍可见，在物理 IR 中已省略。
bench 输出汇总计数、`functions`、`equivalent_functions`、`conflict_free_functions` 与 `by_k`。
bench 目标为全部等价且零冲突，移动消除比例至少 0.60，`seconds` 不超过 0.65。
`peak_rss_bytes` 不超过 64 MiB。计时包括生成、解析、分配和两次解释执行。

## Example

```text
INPUT a 40
BLOCK entry
CONST two 2
ADD R0 a two
RET R0
```
