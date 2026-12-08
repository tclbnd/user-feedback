# ewmastat

非均匀时间戳连续时间指数衰减二元在线统计工具（Python + C11 扩展）。

## 命令入口

```bash
make all
make test
make asan
python3 -B ewmastat.py bench
```

## API 规范

模块 `ewmastat.py` 提供：

```python
ewm_summary(ts, xs, ys, half_life=10.0) -> dict
```

- **输入参数**：
  - `ts`, `xs`, `ys`：等长一维浮点序列（支持 `array('d')`、`list`、可写 `memoryview`），至少 1 个元素；
  - `ts` 必须单调非递减（允许相等时间戳 `ts[i] == ts[i-1]`）；
  - 若序列为空、长度不等、包含 `NaN`/`±Inf`、存在时间倒退 `ts[i] < ts[i-1]`、或 `half_life <= 0` / 非有限值，须抛出 `ValueError`。
- **连续时间指数权重定义**：
  - 记末时刻 $T = t_{n-1}$，各历史样本的相对衰减权重为 $w_i = 2^{-(T - t_i)/\tau}$（其中 $\tau = \text{half\_life}$），$W = \sum w_i$、$W_2 = \sum w_i^2$；
  - `mean_x`, `mean_y`：按权重 $w_i$ 归一化的指数加权均值；
  - `var_x`, `var_y`, `cov_xy`：采用可靠性权重无偏修正（分母 $W - W_2 / W$）的指数加权方差与协方差；当 $W - W_2 / W \le 10^{-15} W$（如单点或超大断流后仅剩单点有效质量）时返回 `0.0`；方差严格非负；
  - `corr_xy`：`cov_xy / sqrt(var_x * var_y)`（严格钳制在 `[-1.0, 1.0]`；任一方差为 `0.0` 时返回 `0.0`）；
  - `n_eff`：有效样本量 $W^2 / W_2$（严格 $\ge 1.0$）。

## 数值稳健性设计

- **大基线抗相消**：核心采用加权 Welford 在线递推，只对差分 `(x - mean)` 运算；并在首观测处建立平移坐标系（`u = x - x_0`），使中间量始终为 O(波动) 而非 O(基线) 量级。因此即便观测带有 `~1e10`（乃至更大）的公共常数偏移，方差/协方差也不会出现灾难性相消或负方差。
- **超大断流**：以相邻时间戳差 `gap = t_i - t_{i-1}` 计算衰减 `d = 2^{-gap/tau}`；极大 `gap` 使 `d` 下溢为 `0`，状态自然收敛为仅剩新样本，不会有除零或 `NaN`。
- **同时间戳突发**：`gap = 0 ⇒ d = 1`，退化为普通可靠性加权无偏样本矩；`W = W_2 = n` 时 `n_eff = n`。
- **时间平移/缩放不变**：仅依赖相邻差值（Sterbenz 引理保证相近大数之差精确），因此整体平移时间戳、或同比例换算时间单位与 `half_life`，权重及结果不变。
- **仿射等变**：观测平移/缩放满足 `var -> b² var`、`cov -> b_x b_y cov`、`corr` 随符号翻转，`n_eff` 不变。
- **非法输入**：由原生核统一校验并返回错误码，Python 层映射为 `ValueError`。

## 原生加速与零拷贝

`src/ekernel.c` 提供单遍扫描的 C11 核 `ekernel_ewm`，经 `ctypes` 以零拷贝方式直接读取 `array('d')` / 可写 `memoryview` 的底层缓冲；共享库在导入时预加载，运行期每 50 万点只分配固定 7 个 double 的输出数组。纯 Python 回退实现与原生核采用完全相同的递推，保证在共享库缺失时结果一致。

## 性能与内存目标

`python3 -B ewmastat.py bench` 对 `500,000` 条非均匀时间戳二元观测流执行完整计算：
- 墙钟总耗时 `<= 0.08s`（实测约 `0.006s`，仅统计 `ewm_summary` 计算）；
- 峰值驻留内存 `<= 48 MiB`（实测约 `30 MiB`）；
- `make asan` 零报错（AddressSanitizer + UndefinedBehaviorSanitizer）。
