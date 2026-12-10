# posegraph

二维平面 SE(2) 位姿图非线性最小二乘优化引擎（C++17）。

## 数学模型与目标契约

图由 `N` 个位姿节点 `x_i = (px_i, py_i, theta_i)`（`id` 为 `0..N-1`）和 `M` 条相对约束边 `(i, j, dx, dy, dtheta, Omega)` 构成：
- 角度规整函数 `wrap(a)` 将任意弧度归一化至 `(-pi, pi]`。
- 源节点 `i` 的旋转矩阵 `R_i = [[cos(th_i), -sin(th_i)], [sin(th_i), cos(th_i)]]`。
- 局部坐标系残差向量：
  `e_ij = [ R_i^T * ([px_j - px_i, py_j - py_i]^T) - [dx, dy]^T ; wrap(th_j - th_i - dtheta) ]`
- 对称正定信息矩阵 `Omega_ij`（输入上三角 `i11 i12 i13 i22 i23 i33`），边平方马氏误差 `s_ij = e_ij^T * Omega_ij * e_ij`。
- 核函数与总目标 `F(x) = 0.5 * sum_edges rho(s_ij)`：
  - `NONE`：`rho(s) = s`
  - `HUBER delta`：`s <= delta^2` 时 `rho(s) = s`，否则 `rho(s) = 2 * delta * sqrt(s) - delta^2`
  - `CAUCHY c`：`rho(s) = c^2 * ln(1 + s / c^2)`
- 锚点约束：由 `ANCHOR <id>` 指定的节点（默认 `0`）在优化全过程中保持初始 `(px, py, theta)` 不变（`anchor_drift <= 1e-12`）。所有输出节点航向角须满足 `-pi < theta_i <= pi`。

## 命令入口

```bash
make all
make test
make asan
./posegraph solve <graph.txt> [--dump <out.txt>]
./posegraph bench
```

## 图文件格式（`graph.txt`）

每行一条指令（忽略空行与 `#` 注释）：
- `ANCHOR <id>`（默认 0）
- `KERNEL <NONE|HUBER|CAUCHY> [param]`（默认 `NONE`）
- `MAX_ITERS <k>`（默认 40）
- `VERTEX <id> <px> <py> <theta>`
- `EDGE <i> <j> <dx> <dy> <dtheta> <i11> <i12> <i13> <i22> <i23> <i33>`

## 输出格式与性能门槛

- `./posegraph solve <graph.txt>` 输出单行 JSON：
  `{"ok":true,"nodes":N,"edges":M,"iters":K,"chi2_init":...,"chi2_final":...,"robust_cost_init":...,"robust_cost_final":...,"grad_inf":...,"anchor_drift":...,"max_theta_oob":...,"digest":"16hex"}`
  其中 `chi2 = sum(s_ij)`，`robust_cost = 0.5 * sum(rho(s_ij))`，`grad_inf` 为自由变量上目标梯度的无穷范数，`max_theta_oob` 为所有节点航向角超出 `(-pi, pi]` 的最大违背量。
- `./posegraph bench`：2,500 节点、6,500+ 边二维闭环网格（含跨 `±pi` 大角度回转与 3% 错误闭环外点，采用 `CAUCHY 4.0` 优化），要求 `ok == true`、`inlier_rmse <= 0.08`、`anchor_drift <= 1e-12`、`max_theta_oob == 0`、`seconds <= 0.70`、峰值 RSS `<= 64 MiB`。
