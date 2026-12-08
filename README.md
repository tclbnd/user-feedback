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
  - `ts`, `xs`, `ys`：等长一维浮点序列（支持 `array('d')`、`list`），至少 1 个元素；
  - `ts` 必须单调非递减（允许相等时间戳 `ts[i] == ts[i-1]`）；
  - 若序列为空、长度不等、包含 `NaN`/`±Inf`、存在时间倒退 `ts[i] < ts[i-1]`、或 `half_life <= 0` / 非有限值，须抛出 `ValueError`。
- **连续时间指数权重定义**：
  - 记末时刻 $T = t_{n-1}$，各历史样本的相对衰减权重为 $w_i = 2^{-(T - t_i)/\tau}$（其中 $\tau = \text{half\_life}$），$W = \sum w_i$、$W_2 = \sum w_i^2$；
  - `mean_x`, `mean_y`：按权重 $w_i$ 归一化的指数加权均值；
  - `var_x`, `var_y`, `cov_xy`：采用可靠性权重无偏修正（分母 $W - W_2 / W$）的指数加权方差与协方差；当 $W - W_2 / W \le 10^{-15} W$（如单点或超大断流后仅剩单点有效质量）时返回 `0.0`；方差严格非负；
  - `corr_xy`：`cov_xy / sqrt(var_x * var_y)`（严格钳制在 `[-1.0, 1.0]`；任一方差为 `0.0` 时返回 `0.0`）；
  - `n_eff`：有效样本量 $W^2 / W_2$（严格 $\ge 1.0$）。

## 性能与内存目标

`python3 -B ewmastat.py bench` 对 `500,000` 条非均匀时间戳二元观测流执行完整计算：
- 墙钟总耗时 `<= 0.08s`；
- 峰值驻留内存 `<= 48 MiB`；
- `make asan` 零报错。
