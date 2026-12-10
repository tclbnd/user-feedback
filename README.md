# weno1d

一维理想气体可压缩欧拉方程高阶守恒求解器（C++17）。

## 物理方程与状态定义

在区间 `[xmin, xmax]` 的 `nx` 个均匀单元（步长 `dx = (xmax - xmin) / nx`，格心 `x_i = xmin + (i + 0.5) * dx`）上求解守恒律：

- 守恒变量：`U = (rho, m, E)`，其中 `m = rho * u`，压强 `p = (gamma - 1) * (E - 0.5 * m^2 / rho)`，声速 `c = sqrt(gamma * p / rho)`，默认 `gamma = 1.4`。
- 通量：`F(U) = (m, m * u + p, (E + p) * u)`。
- 边界条件支持：`OUTFLOW`（零梯度外推）、`REFLECTIVE`（固壁镜面反射：`rho, E` 偶对称，`u, m` 奇对称取反）、`PERIODIC`（周期环绕）。
- 时间步长受 `cfl` 约束：`dt = min(cfl * dx / max_i(|u_i| + c_i), t_end - t)`。

## 命令入口

```bash
make all
make test
make asan
./weno1d run <case.txt> [--dump <out.csv>]
./weno1d bench
```

## 场景配置格式（`case.txt`）

每行 `key value`（忽略空行与 `#` 注释）：
- `preset`：`sod` | `shu_osher` | `double_rarefaction` | `blast_sym` | `uniform` | `custom`
- 可选覆写参数：`nx`、`xmin`、`xmax`、`t_end`、`gamma`、`cfl`、`bc_left`、`bc_right`、`max_steps`
- 当 `preset custom` 时，可用若干 `segment x0 x1 rho u p` 指定分段初始状态，以及可选 `sin_rho x0 x1 amp freq phase` 在 `[x0, x1]` 上对密度叠加 `amp * sin(freq * x + phase)`。

内置标准预设：
- `sod`：`[0, 1]`，`t_end=0.2`，`nx=400`，`OUTFLOW/OUTFLOW`，`x<0.5: (1.0, 0, 1.0)`，`x>=0.5: (0.125, 0, 0.1)`。
- `shu_osher`：`[-5, 5]`，`t_end=1.8`，`nx=400`，`OUTFLOW/OUTFLOW`，`x<-4: (3.857143, 2.629369, 10.33333)`，`x>=-4: (1 + 0.2*sin(5*x), 0, 1.0)`。
- `double_rarefaction`：`[0, 1]`，`t_end=0.15`，`nx=400`，`OUTFLOW/OUTFLOW`，`x<0.5: (1.0, -2.0, 0.4)`，`x>=0.5: (1.0, 2.0, 0.4)`。
- `blast_sym`：`[0, 1]`，`t_end=0.35`，`nx=400`，`REFLECTIVE/REFLECTIVE`，`x<0.25: (1.0, 1.5, 5.0)`，`0.25<=x<=0.75: (1.0, 0.0, 0.1)`，`x>0.75: (1.0, -1.5, 5.0)`。
- `uniform`：`[0, 1]`，`t_end=0.2`，`nx=128`，`PERIODIC/PERIODIC`，全场 `(1.2, 0.0, 1.5)`。

## 输出与验收契约

- `./weno1d run <case.txt>` 输出单行 JSON：
  `{"ok":true,"preset":"...","steps":S,"t":T,"nx":N,"min_rho":...,"min_p":...,"max_rho":...,"mass_init":...,"mass_final":...,"mass_rel_err":...,"energy_init":...,"energy_final":...,"energy_rel_err":...,"mom_init":...,"mom_final":...,"mom_abs_err":...,"sym_err":...,"highfreq_span":...,"l1_rho_sod":...,"l1_p_sod":...,"digest":"16hex"}`
  其中 `highfreq_span` 为 `x in [0.5, 2.4]` 范围内密度最大与最小值之差（无格点时为 `0`）；`l1_rho_sod`/`l1_p_sod` 在 `preset=sod` 且 `gamma=1.4` 时相对内置精确黎曼解计算网格加权 L1 误差（其余预设为 `0`）。
- 封闭固壁与周期边界：`mass_rel_err <= 1e-12`、`energy_rel_err <= 1e-12`（周期边界 `mom_abs_err <= 1e-12`）；对称工况 `sym_err <= 1e-12`。
- 保正：`min_rho > 0`、`min_p > 0`、无 `NaN`/`Inf`（不可靠非守恒强制钳位破坏总能守恒）。
- 精度：`sod`（`nx=400`）`l1_rho_sod <= 0.012`、`l1_p_sod <= 0.012`、`max_rho <= 1.005`；`shu_osher`（`nx=400`）`highfreq_span >= 0.72`。
- `./weno1d bench`：运行 `nx=1000` `shu_osher`（`t_end=1.8`）与 `nx=400` `blast_sym`（`t_end=0.35`），总耗时 `<= 0.70s`、峰值 RSS `<= 48 MiB`。
