# lpdual — 零依赖高精度线性规划求解与可验证数学证书引擎

## 概览

`lpdual` 是纯 C++17 实现的零外部依赖线性规划求解器，支持带上下界与自由变量的混合约束最小化模型，并为每一种判定结果（`OPTIMAL`、`INFEASIBLE`、`UNBOUNDED`）输出可独立核验的数学证书。

## 构建与运行

```bash
make all
./lpdual solve <model.lp>
./lpdual bench
make test
make asan
```

## 输入模型协议

纯文本逐行描述线性最小化问题 $\min c^T x$（忽略空行和 `#` 注释）：

1. `DIMS <n_vars> <n_cons>`：必须首先声明且仅出现一次，`n_vars >= 1`，`n_cons >= 0`。
2. `OBJ <c_0> <c_1> ... <c_{n-1}>`：必须恰好出现一次，给出目标向量 $c$（有限浮点数）。
3. `BOUNDS <var_idx> <lb> <ub>`（可选，默认所有变量 `lb = 0`, `ub = inf`）：
   - `var_idx` 为 `0..n_vars-1`；
   - `<lb>` 可为有限浮点数或 `-inf`；`<ub>` 可为有限浮点数或 `inf`；
   - 若 `lb > ub` 则为非法模型，须报 `INVALID`（退出码 `1`）。同一变量重复声明 `BOUNDS` 视为非法。
4. `CON <con_idx> <op> <rhs> <var:coeff> ...`：
   - 必须完整覆盖 `con_idx = 0..n_cons-1`（不可重复、不可越界、不可遗漏）；
   - `<op>` 为 `<=`、`>=` 或 `=`；
   - `<rhs>` 为有限浮点数（允许为负或零）；
   - 后续 0 个或多个稀疏项 `<var_idx>:<coeff>`（重复列索引的系数应累加，或拒绝非法索引/非有限系数）。

非法输入（文件不存在、语法错、维度不符、遗漏 `OBJ` 或约束、`lb > ub`、`NaN`/`Inf` 系数等）须退出码 `1` 并向 `stdout` 输出：

```json
{"ok":false,"error":"INVALID"}
```

## 输出与数学证书规范

`./lpdual solve <model.lp>` 求解成功时返回退出码 `0`，向 `stdout` 输出单行 JSON：

### 1. `OPTIMAL`

```json
{"ok":true,"status":"OPTIMAL","objective":-12.50000000,"dual_objective":-12.50000000,"x":[...],"y":[...]}
```

须严格满足（容差 `1e-6`）：
- **原可行性**：对所有约束满足 $A_i x \le b_i + 10^{-6}$（`<=`）、$A_i x \ge b_i - 10^{-6}$（`>=`）或 $|A_i x - b_i| \le 10^{-6}$（`=`），且所有变量满足 $l_j - 10^{-6} \le x_j \le u_j + 10^{-6}$；
- **对偶可行性与强对偶**：对偶向量 $y \in \mathbb{R}^m$ 满足 `<=` 约束 $y_i \le 10^{-6}$、`>=` 约束 $y_i \ge -10^{-6}$、`=` 约束 $y_i$ 自由；令约化成本 $r = c - A^T y$，对所有变量满足：若 $l_j = -\infty$ 则 $r_j \le 10^{-6}$；若 $u_j = +\infty$ 则 $r_j \ge -10^{-6}$；且对偶目标值
  $$d^* = b^T y + \sum_{j: r_j > 0} r_j l_j + \sum_{j: r_j < 0} r_j u_j$$
  满足 $|c^T x - d^*| \le 10^{-5} \cdot (1 + |c^T x|)$（`objective` 等于 $c^T x$，`dual_objective` 等于 $d^*$）。

### 2. `INFEASIBLE`

```json
{"ok":true,"status":"INFEASIBLE","farkas_y":[...]}
```

`farkas_y`（长度 `n_cons`）须构成可独立验真的 Farkas 不可行证书：
- 对 `<=` 约束 $y_i \le 10^{-6}$；对 `>=` 约束 $y_i \ge -10^{-6}$；对 `=` 约束 $y_i$ 自由；
- 令 $s = A^T y \in \mathbb{R}^n$：对每个 $j$，若 $s_j > 10^{-7}$ 则须 $u_j < \infty$，若 $s_j < -10^{-7}$ 则须 $l_j > -\infty$；
- 满足严格矛盾不等式：
  $$y^T b - \sum_{j: s_j > 0} s_j u_j - \sum_{j: s_j < 0} s_j l_j > 10^{-6}$$
  （此式直接蕴含任意满足 $l \le x \le u$ 的 $x$ 必有 $y^T (A x) \le \sum_{s_j>0} s_j u_j + \sum_{s_j<0} s_j l_j < y^T b$，与 $y^T(Ax) \ge y^T b$ 矛盾！）。

### 3. `UNBOUNDED`

```json
{"ok":true,"status":"UNBOUNDED","x":[...],"ray":[...]}
```

须提供合法可行起点 `x` 与无界衰退方向 `ray`（$d$）：
- `x` 满足全部约束与变量上下界（容差 `1e-6`）；
- `ray` 满足齐次约束：$A_i d \le 10^{-6}$（`<=`）、$A_i d \ge -10^{-6}$（`>=`）、$|A_i d| \le 10^{-6}$（`=`），且对 $u_j < \infty$ 有 $d_j \le 10^{-6}$，对 $l_j > -\infty$ 有 $d_j \ge -10^{-6}$；
- 满足严格下降：$c^T d < -10^{-6}$。

## 基准命令 `./lpdual bench`

构建并求解内置的 `120` 组混合结构线性规划实例（包含资源分配、上下界混合约束、退化防循环、不可行与无界实例），逐一通过独立数学证书验真后输出单行 JSON：

```json
{"ok":true,"instances":120,"verified":120,"optimal":90,"infeasible":15,"unbounded":15,"checksum":"...","seconds":0.062100,"peak_rss_bytes":12582912}
```

验收指标：`ok == true`、`instances == 120`、`verified == 120`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
