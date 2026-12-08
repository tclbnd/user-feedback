# quantstat

大规模一维带权稳健位置与尺度统计工具（Python + C11 扩展）。

## 命令入口

```bash
make all
make test
make asan
python3 -B quantstat.py bench
```

## API 规范

模块 `quantstat.py` 提供：

```python
summarize(xs, ws, qs=(0.1, 0.25, 0.5, 0.75, 0.9), alpha=0.1, huber_k=1.345) -> dict
```

- **输入参数**：
  - `xs`, `ws`：等长一维数值序列（支持 `array('d')`、`memoryview`、`list`），至少 1 个元素；
  - 若 `xs`/`ws` 长度不等、为空、包含 `NaN` 或 `±Inf`、存在负权重 `w < 0`、正权重总和为 `0`、任一 `q` 不在 `[0, 1]`、`alpha` 不在 `[0, 0.5)` 或 `huber_k <= 0`，均须抛出 `ValueError`；
  - 权重为 `0` 的样本对全部统计量均无任何影响（即便其 `x` 值极大）。
- **返回字典**：
  - `quantiles`：与 `qs` 等长的 `list[float]`，采用带权经验分布对称中点分位口径（剔除零权样本、按 `x` 升序合并同值权重后，对 $q \in (0,1)$ 取下分位 $F(x)\ge q$ 与上分位 $F(x)>q$ 的算术均值，$q=0$ 取最小有效值、$q=1$ 取最大有效值，严格满足置换不变与镜像对称 $Q_q(-x) = -Q_{1-q}(x)$）；
  - `median`：带权中位数（即 `q = 0.5` 分位数）；
  - `mad`：规范化带权绝对中位差 `1.4826 * weighted_median(|x_i - median|, w)`；
  - `trimmed_mean`：双侧 `alpha` 带权截尾均值——按 `x` 升序仅保留累计权重区间 $[\alpha W, (1 - \alpha) W]$ 内的精确质量（边界样本按落入区间的精确部分权重计入），再求加权平均；
  - `huber_loc`：带权 Huber M-位置估计（以 `median` 为初值、`mad` 为固定尺度参数 `s`、阈值 `k = huber_k`，迭代求加权稳健位置直至收敛 `|delta| <= 1e-12 * max(1, s)`；当 `mad == 0` 时直接返回 `median`）；
  - `n_effective`：正权重样本条数（`int`）。

## 性能与内存目标

`python3 -B quantstat.py bench` 对 `500,000` 条带权样本执行完整 `summarize`：
- 墙钟总耗时 `<= 0.18s`；
- 峰值驻留内存 `<= 48 MiB`；
- `make asan` 零报错。
