# vortex2d

二维无量纲不可压流体。两个坐标均位于 `[0, 2π)`，对边周期相接。涡量和零均值流函数满足

```text
∂ω/∂t + J(ψ,ω) = ν Δω
−Δψ = ω
J(ψ,ω) = ψ_x ω_y − ψ_y ω_x
(u,v) = (−ψ_y, ψ_x)
```

## 运行

```sh
make
./vortex2d run --case taylor_green --n 32 --nu 0.1 --dt 0.004 --steps 125
./vortex2d bench --n 128 --steps 200
make test
make asan
```

方网格每边点数为 8 至 512 之间的 2 的幂。黏度非负，步长为正，步数为 0 至 2000。零步用于读取初态。请按网格和黏度选取稳定的时间步长。所有选项均必填，顺序任意。标准基准用 `double_shear`、黏度 0.001、步长 0.01，输出格式与普通运行相同。

- `taylor_green` 为解析衰减涡，涡量是 (2 sin(x) sin(y) exp(−2νt))。
- `double_shear` 为带横向扰动的双剪切层，初态涡量是 `sin(y) − 0.35 sin(3y) + 0.45 cos(x+y) + 0.3 sin(2x−y)`。
- `dipole` 为一对宽涡核和它们的半周旋转像。设 `G(a,b) = exp(2.5(cos(x−a)+cos(y−b)−2))`，初态为 `G(1,1.6)+G(−1,−1.6)−G(2.2,1.4)−G(−2.2,−1.4)`。

## JSON 输出

每次成功运行向标准输出写一行 JSON。

| 字段 | 定义 |
| --- | --- |
| `case`、`n`、`steps` | 算例、每边网格点数、步数 |
| `l2_err`、`linf_err` | 终态涡量相对解析场的均方根误差、最大绝对误差；非解析算例为 `null` |
| `circulation_drift` | 终态与初态涡量面积积分之差的绝对值 |
| `energy_start`、`energy_end` | 初末态动能，等于 `ψω/2` 的面积积分 |
| `enstrophy_start`、`enstrophy_end` | 初末态拟涡能，等于 `ω²/2` 的面积积分 |
| `symmetry_err` | 终态与半周旋转场的最大绝对涡量差；双剪切层为 `null` |
| `divergence_err` | 终态速度场离散散度的最大绝对值 |
| `rms_change` | 初末态涡量差的均方根 |
| `seconds` | 程序内部计时的构建初态、演化与计算诊断量耗时 |

失败时退出码为 2，输出含 `error` 的 JSON 对象。非法参数为 `ERR_ARGS`，超出当前网格容量为 `ERR_GRID_CAP`，非有限计算结果为 `ERR_NUMERIC`，无法分配所需内存为 `ERR_MEMORY`。
