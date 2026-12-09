# histstat

大规模带权离散信息统计（熵、互信息、NMI、JSD、Gini 不纯度与 Kish 有效样本量）工具（Python + C11 扩展）。

## 命令入口

```bash
make all
make test
make asan
python3 -B histstat.py bench
```

## API 规范

模块 `histstat.py` 提供：

```python
analyze(a, b, w, n_bins=32) -> dict
```

- **输入参数**：
  - `a`, `b`：等长离散类别编号序列（支持 `array('i')`、`list`），合法取值 `0 <= val < n_bins`（`1 <= n_bins <= 256`）；
  - `w`：等长非负浮点权重序列（支持 `array('d')`、`list`）；
  - 若序列为空、长度不等、`n_bins` 超出 `[1, 256]`、类别越界、权重为负或非有限值（`NaN`/`±Inf`）、正权重总和为 `0`，均须抛出 `ValueError`；
  - `w == 0` 的样本对全部统计量无任何影响。
- **返回字典**（对数均采用自然对数 $\ln$）：
  - `h_a`, `h_b`, `h_ab`：带权边缘熵 $H(A)$、$H(B)$ 与联合熵 $H(A, B)$；
  - `mi`：带权互信息 $I(A; B) \ge 0$；
  - `nmi`：规范化互信息 $\frac{2 I(A; B)}{H(A) + H(B)}$；当 $H(A) + H(B) == 0$ 时返回 `0.0`；
  - `jsd`：边缘分布 $P_A$ 与 $P_B$ 之间的对称 Jensen-Shannon 散度 $\text{JSD}(P_A \| P_B) \in [0, \ln 2]$；
  - `gini_a`：分布 $P_A$ 的基尼不纯度 $1 - \sum_k p_k^2$；
  - `n_eff`：Kish 有效样本量 $\frac{(\sum w_i)^2}{\sum w_i^2}$；
  - `n_pos`：正权重样本条数（`int`）。

## 性能与内存目标

`python3 -B histstat.py bench` 对 `500,000` 条带权样本执行完整 `analyze`：
- 墙钟总耗时 `<= 0.08s`；
- 峰值驻留内存 `<= 48 MiB`；
- `make asan` 零报错。
