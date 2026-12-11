# bddsat — 零依赖规范有序二元决策图（ROBDD）符号验证与模型计数引擎

## 概览

`bddsat` 是纯 C++17 实现的零外部依赖约简有序二元决策图（ROBDD, Bryant 1986）引擎，支持布尔函数规范表示、量词消去、变量替换、128 位精确模型计数（`SATCOUNT`）、形式化等价证明与符号有限状态机不动点可达性求解。

## 构建与运行

```bash
make all
./bddsat run <script.bdd>
./bddsat bench
make test
make asan
```

`make test` 运行基础功能、128 位精确计数/作用域、错误脚本处理与随机语义交叉验证（对照暴力求值）四组测试；`make asan` 在 AddressSanitizer/UBSan 构建下重新执行脚本协议与基准验证。

## 脚本协议（`./bddsat run <script.bdd>`）

每行一条指令（忽略空行和 `#` 注释），首条有效指令必须为 `VARS <num_vars>`（`1 <= num_vars <= 120`），变量编号为 `0..num_vars-1`（按编号升序作为决策图变量顺序）。

命名公式寄存器（名称须由字母/数字/下划线组成）支持覆盖重绑定；所有查询指令向 `stdout` 输出单行 JSON；脚本全部合法执行后返回退出码 `0`。遇到未初始化 `VARS`、变量越界、引用未定义公式名、语法错或非法参数，退出码为 `1` 并向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。

### 支持指令

1. `VARS <n>`：声明全局布尔变量总数 `n`（`1 <= n <= 120`，必须位于首行且仅出现一次）。
2. `CONST <dst> <0|1>`：绑定常量假（`0`）或常量真（`1`）。
3. `VAR <dst> <var_idx>`：绑定单变量投影公式 $x_{\text{var\_idx}}$。
4. `NOT <dst> <src>`：逻辑非 $\neg \text{src}$。
5. `APPLY <dst> <AND|OR|XOR|IMP|IFF> <a_name> <b_name>`：二元布尔组合。
6. `RESTRICT <dst> <src> <var_idx> <0|1>`：余因子限制 $\text{src}|_{x_{\text{var\_idx}} = b}$。
7. `EXISTS <dst> <src> <v1> [v2 ...]`：对一个或多个变量做存在量词消去 $\exists v_1 v_2\dots\, \text{src}$。
8. `FORALL <dst> <src> <v1> [v2 ...]`：对一个或多个变量做全称量词消去 $\forall v_1 v_2\dots\, \text{src}$。
9. `RENAME <dst> <src> <from1:to1> [from2:to2 ...]`：同步将变量 `from_i` 替换为 `to_i`（支持一般合成替换，不要求映射单调保序）。
10. `REACH <dst> <init_name> <trans_name> <cur_v0:next_v0> [cur_v1:next_v1 ...]`：从初始状态集 `init` 沿转移关系 `trans` 反复执行符号像计算 $R_{k+1} = R_k \lor (\exists \text{cur}. (R_k \land T))[\text{next} \to \text{cur}]$ 直至不动点，将可达状态集绑定到 `<dst>`。
11. `DEL <name>`：删除命名绑定以释放引用。
12. `GC`：对未被引用的内部决策图节点执行标记-清扫回收，输出 `{"op":"gc","ok":true,"live_nodes":L,"freed_nodes":F}`。
13. `EQUIV <a> <b>`：输出两公式是否逻辑等价：`{"op":"equiv","ok":true,"equal":true|false}`。
14. `SATCOUNT <name> [n_vars_scope]`：在指定变量总数（默认 `VARS` 声明的 `n`，或显式传入 `k` 满足 `1 <= k <= 120` 且不小于公式出现的最大变量号 `+ 1`）下精确统计满足赋值总数（以十进制字符串输出支持 128 位整数，不溢出），输出 `{"op":"satcount","ok":true,"count":"<decimal_u128>","nodes":N}`（其中 `nodes` 为该公式的约简规范节点数，不含常量终节点 0/1）。

## 基准命令 `./bddsat bench`

内置三项高难形式化验证与模型计数任务：
1. **12 位纹波进位加法器 vs 12 位超前进位加法器（36 变量）**：全部 13 位输出（12 位和 + 最终进位）ROBDD 规范等价性证明；
2. **10 皇后问题（100 个布尔变量）**：精确构造全局约束 ROBDD 并以 `SATCOUNT` 验证总解数恰好为 `724`；
3. **10 位带禁用态与跳变约束同步状态机不动点可达性（20 变量）**：求完整可达状态集并校验精确可达状态数。

输出单行 JSON：
```json
{"ok":true,"adder12_equiv":true,"queens10_count":"724","fsm_reachable":"...","checksum":"...","seconds":0.085000,"peak_rss_bytes":16777216}
```

验收指标：`ok == true`、`adder12_equiv == true`、`queens10_count == "724"`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
