# pdesolver — 零依赖二维各向异性对流扩散反应方程混合边界二阶隐式稀疏求解器

## 概览

`pdesolver` 是纯 C++17 实现的零外部依赖二维偏微分方程数值求解引擎，在单位正方形区域 $\Omega = [0, 1] \times [0, 1]$ 上求解二维各向异性对流-扩散-反应方程：

$$\frac{\partial u}{\partial t} + v_x \frac{\partial u}{\partial x} + v_y \frac{\partial u}{\partial y} = D_x \frac{\partial^2 u}{\partial x^2} + D_y \frac{\partial^2 u}{\partial y^2} - r u + f(x, y, t)$$

支持 Dirichlet、Neumann 与 Robin 混合边界二阶离散、Crank-Nicolson 无条件稳定二阶时间推进与稀疏线性方程高效迭代求解。

## 构建与运行

```bash
make all
./pdesolver solve <config.json>
./pdesolver bench
make test
make asan
```

## 问题配置协议（`<config.json>`）

输入为单个 JSON 对象，支持字段如下：
- `case`（必填字符串）：`"mms_dirichlet"` | `"mms_mixed"` | `"neumann_conserve"` | `"stiff_aniso"`
- `nx`, `ny`（必填整数）：均匀网格节点数，范围 `[5, 257]`，步长 $h_x = 1/(N_x-1)$、$h_y = 1/(N_y-1)$，节点 $x_i = i h_x$、$y_j = j h_y$
- `steps`（必填整数）：时间步数，范围 `[1, 5000]`
- `dt`（必填浮点数）：时间步长，要求 `dt > 0` 且有限
- `dx`, `dy`（必填浮点数）：各向异性扩散系数，要求 `dx > 0`、`dy > 0`
- `vx`, `vy`（可选浮点数，默认 `0.0`）：对流速度
- `r`（可选浮点数，默认 `0.0`）：线性反应衰减系数，要求 `r >= 0`
- `robin_alpha`, `robin_beta`（仅 `mms_mixed` 可选，默认 `1.0` 与 `1.0`）：Robin 边界 $\alpha u + \beta \frac{\partial u}{\partial n} = g$ 系数，要求 `robin_alpha >= 0`、`robin_beta > 0`

### 四个内置标准算例定义

1. **`mms_dirichlet`**（四边 Dirichlet 制造解）：
   - 精确解 $u^*(x, y, t) = e^{-t}\sin(\pi x)\sin(\pi y)$；
   - 四条边界均施加精确解 Dirichlet 值（为 `0`），源项 $f(x, y, t) = u^*_t + v_x u^*_x + v_y u^*_y - D_x u^*_{xx} - D_y u^*_{yy} + r u^*$；
   - 返回终态离散 $L_2$ 误差 `l2_error`（$\sqrt{h_x h_y \sum (u - u^*)^2}$）与 $L_\infty$ 误差 `linf_error`。
2. **`mms_mixed`**（混合边界制造解）：
   - 精确解 $u^*(x, y, t) = (1 + 0.5 t^2)\cos(\pi x)\left(1 + \cos\left(\frac{\pi}{2} y\right)\right)$；
   - 边界条件：左（$x=0$）与右（$x=1$）为齐次 Neumann（$\frac{\partial u}{\partial n} = 0$）；下（$y=0$）为 Dirichlet $u = 2(1 + 0.5 t^2)\cos(\pi x)$；上（$y=1$）为 Robin $\alpha u + \beta \frac{\partial u}{\partial n} = (\alpha - \frac{\pi}{2}\beta)(1 + 0.5 t^2)\cos(\pi x)$；
   - 源项按精确解解析代入方程求得；须在空间与时间同步细化时保持二阶收敛阶。
3. **`neumann_conserve`**（纯齐次 Neumann 绝热守恒算例）：
   - 要求四边均为齐次 Neumann（$\frac{\partial u}{\partial n} = 0$）、$f \equiv 0$、$v_x = v_y = 0$、$r = 0$；
   - 初值 $u_0(x, y) = 1.0 + \exp\left(-25((x - 0.3)^2 + (y - 0.7)^2)\right)$；
   - 离散梯形总质量定义为 $M(t) = \sum_{i=0}^{N_x-1}\sum_{j=0}^{N_y-1} w_x(i) w_y(j) h_x h_y u_{i,j}(t)$（边界权 $0.5$，内部权 $1.0$）；
   - 输出 `mass_init`、`mass_final` 与相对漂移 `mass_drift = |mass_final - mass_init| / mass_init`。
4. **`stiff_aniso`**（强各向异性刚性传热算例）：
   - 左边界（$x=0$）Dirichlet $u = 1.0$，右边界（$x=1$）Dirichlet $u = 0.0$，下（$y=0$）与上（$y=1$）边界为齐次 Neumann $\frac{\partial u}{\partial n} = 0$；
   - 初值 $u_0(x, y) = (1 - x) + 0.5\sin(\pi x)\cos(\pi y)$，稳态局部热源 $f(x, y, t) = 2.0\exp\left(-20((x - 0.4)^2 + (y - 0.5)^2)\right)$；
   - 用于在大步长高 CFL 刚性条件下检验无条件稳定性、稀疏线性残差精度与求解吞吐。

## 命令行输出与错误处理

1. `./pdesolver solve <config.json>` 成功退出码 `0`，输出单行 JSON：
   `{"op":"solve","ok":true,"case":"...","nx":NX,"ny":NY,"steps":S,"l2_error":E2,"linf_error":EI,"mass_init":M0,"mass_final":M1,"mass_drift":MD,"u_min":UMIN,"u_max":UMAX,"total_linear_iters":IT,"max_rel_residual":RES,"field_hash":"<16hex>"}`
   - 非 MMS 算例（`neumann_conserve`、`stiff_aniso`）的 `l2_error`、`linf_error` 输出 `0.0`；
   - `field_hash` 为对终态网格逐点按行主序格式化 `%.6f\n`（量化容差平滑）或按节点值汇总计算的 64 位 FNV-1a 十六进制摘要。
2. `./pdesolver bench` 成功退出码 `0`，输出单行 JSON：
   `{"ok":true,"dirichlet_order":O1,"mixed_order":O2,"mass_drift":MD,"stiff_iters":IT,"max_rel_residual":RES,"checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 内置四合一基准依次执行：
     1. `mms_dirichlet` 两级细化（`17x17, steps=16, dt=0.02` → `33x33, steps=32, dt=0.01`，`dx=0.2, dy=0.15, vx=0.5, vy=-0.4, r=0.3`）；
     2. `mms_mixed` 两级细化（`17x17, steps=16, dt=0.02` → `33x33, steps=32, dt=0.01`，`dx=0.25, dy=0.10, vx=0.4, vy=-0.3, r=0.5, robin_alpha=1.5, robin_beta=0.8`）；
     3. `neumann_conserve`（`33x33, steps=60, dt=0.01, dx=0.4, dy=0.15`）；
     4. `stiff_aniso`（`65x65, steps=40, dt=0.02, dx=1.0, dy=0.05, vx=0.8, vy=-0.3, r=0.1`）。
   - 性能与质量目标：`ok == true`、`dirichlet_order >= 1.90`、`mixed_order >= 1.88`、`mass_drift <= 1e-11`、`max_rel_residual <= 1e-10`、连续运行 `checksum` 一致、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
3. 任何非法参数、多余参数、缺失文件、非法 JSON、越界参数或算例发散：退出码 `1`，向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。
