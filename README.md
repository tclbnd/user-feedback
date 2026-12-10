# cholldl

大规模稀疏对称矩阵消元重排、`LDL^T` 分解、正定惯性检测与低秩增量更新引擎（纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./cholldl run <case.txt>
./cholldl bench
```

## 核心规范

1. **消元重排与稀疏符号/数值分解分离**：
   - 输入对称矩阵以上三角三元组 `(i, j, val)`（`0 <= i <= j < n`，重复坐标自动累加）给出；
   - `FACTOR [ORDER|NONE]`：默认 `ORDER` 执行近似最小度（AMD / Minimum Degree）重排以抑制含枢纽星形节点与二维网格图的填充元（Fill-in）膨胀，分离符号消元树分析与数值 `LDL^T` 分解；`NONE` 按原编号分解用于对照填充量。
2. **精确主元惯性检测与零 `NaN` 容错**：
   - 严格统计分解后对角矩阵 `D` 的正主元、零主元与负主元个数 `(pos, zero, neg)`（奇异判定阈值 `tol = 1e-12 * max(1.0, max_diag)`，`|d_k| <= tol` 计为零主元且不发生除零，绝不产出 `NaN` 或 `Inf`）；
   - `spd` 为真当且仅当 `pos == n && zero == 0 && neg == 0`。
3. **同稀疏模式低成本重分解与精确秩一修正**：
   - `REFACTOR`：复用既有重排与符号分析结构，在原稀疏模式上仅重新执行数值 `LDL^T` 分解；
   - `RANK1 <alpha> <k> <i1> <v1> ... <ik> <vk>`：对当前系统精确施加秩一更新 `A <- A + alpha * v * v^T`（支持正升级与负降级），精确维护更新后的惯性 `(pos, zero, neg)` 与 `spd` 状态，后续求解与整阵重分解的相对残差差 `<= 1e-11`。
4. **高精度求解**：
   - 对非奇异系统求解 `Ax = b` 满足相对残差 `||Ax - b||_2 / max(1, ||b||_2) <= 1e-11`；奇异系统（`zero > 0`）安全返回 `{"op":"solve","ok":false,"error":"SINGULAR"}`。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `MATRIX <n> <nnz_upper>`，随后 `nnz_upper` 行 `<i> <j> <val>`（`0 <= i <= j < n`）；
- `FACTOR [ORDER|NONE]`：输出 `{"op":"factor","ok":true,"n":N,"nnz_l":NNZL,"pos":P,"zero":Z,"neg":G,"spd":B,"fill_ratio":R}`；
- `REFACTOR <nnz_upper>`，随后 `nnz_upper` 行 `<i> <j> <val>`：输出 `{"op":"refactor","ok":true,"nnz_l":NNZL,"pos":P,"zero":Z,"neg":G,"spd":B}`；
- `RANK1 <alpha> <k> <i1> <v1> ... <ik> <vk>`：输出 `{"op":"rank1","ok":true,"pos":P,"zero":Z,"neg":G,"spd":B}`；
- `SOLVE <b0> ... <b_{n-1}>`：输出 `{"op":"solve","ok":true,"x":[...],"rel_res":R}`（或 `SINGULAR`）；
- `SOLVE_SEED <seed>`：使用确定性伪随机右端项求解，输出 `{"op":"solve","ok":true,"rel_res":R,"x_norm":XN,"digest":"..."}`。

指令、维度、坐标越界（含 `i > j`）或非有限浮点非法时退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能门槛

- `./cholldl bench`：25,000 维含枢纽星形耦合的二维有限差稀疏对称正定矩阵重排分解 + 20 次右端项与秩一更新求解，须满足 `ok == true`、`n >= 25000`、`spd == true`、`max_rel_res <= 1e-11`、`seconds <= 0.70`、峰值 RSS `<= 80 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
