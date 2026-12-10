# kendall

核算大规模带权双向 Kendall Tau-b 秩相关、非对称方向相关 Somers' $D(y \mid x)$、一致/反向权重占比及唯一坐标点数。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B kendall.py audit examples/sample.bin
python3 -B kendall.py gen readings.bin --rows 500000
python3 -B kendall.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `KTAU01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：布局 0 为 `<ddd`（`x, y, weight`），布局 1 为 `<ddQ`（`x, y` 与不超过 `2**53` 的整数权重计数）。文件字节长度必须严格等于 `24 + 24n` 且 `n >= 1`。

Python 接口 `audit(flat_rows, *, shard_rows=4096)` 接收平铺 `(x, y, weight)` 序列或迭代器，`audit_file(path, *, shard_rows=4096)` 读取二进制文件。`shard_rows` 为任意正整数（含超出 64 位无符号整数上限的大整数）；所有记录（含零权行）的 `x, y, weight` 均须有限且权重非负，全体至少有一行正权重；拒绝 `bool` 与字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权行。为保证原子权重拆分合并严格等价，先合并所有完全相同的坐标对 $(x, y)$（`-0.0` 与 `+0.0` 视为相同），记合并后的唯一正权点集为 $\{(x_k, y_k, W_k)\}_{k=1}^{m}$，总权 $W = \sum_{k=1}^{m} W_k > 0$，归一原子权重 $u_k = W_k / W$（满足 $\sum_{k=1}^{m} u_k = 1$）。

在连续测度意义下，对独立同分布抽取的有序点对 $(X, Y), (X', Y')$（权重乘积为 $u_i u_j$，含同点自配对），概率分解恒满足：
$$\text{concordant\_share} + \text{discordant\_share} + \text{tie\_x\_only} + \text{tie\_y\_only} + \text{tie\_xy\_total} = 1$$
其中：
- 一致权重占比 `concordant_share` $= \sum_{x_i < x_j,\; y_i < y_j} 2 u_i u_j \in [0, 1]$；
- 反向权重占比 `discordant_share` $= \sum_{x_i < x_j,\; y_i > y_j} 2 u_i u_j \in [0, 1]$；
- $x$ 结组总占比（含自配对）$T_x = \sum_{g \in X\text{-groups}} U_g^2$，其中 $U_g = \sum_{x_k = x_g} u_k$，非结组占比 $1 - T_x = 2 \sum_{a < b} U_a U_b$；
- $y$ 结组总占比（含自配对）$T_y = \sum_{h \in Y\text{-groups}} V_h^2$，其中 $V_h = \sum_{y_k = y_h} u_k$，非结组占比 $1 - T_y = 2 \sum_{a < b} V_a V_b$；
- 双向结组校正相关 `tau_b` $= (\text{concordant\_share} - \text{discordant\_share}) / \sqrt{(1 - T_x)(1 - T_y)}$；当 $1 - T_x = 0$ 或 $1 - T_y = 0$（即正权行上 $x$ 或 $y$ 全相等）时返回 `null`；
- 非对称方向相关 `somers_d` $= (\text{concordant\_share} - \text{discordant\_share}) / (1 - T_x)$；当 $1 - T_x = 0$（即正权行上 $x$ 全相等）时返回 `null`（仅 $y$ 全相等而 $x$ 不全相等时返回 `0.0`）；
- 唯一坐标点数 `unique_pairs` $= m$（合并相同 $(x, y)$ 后的正权唯一坐标点数）。

成功结果另含 `ok: true`、总行数 `n` 与正权行数 `positive`。

## 不变量与规模目标

对 $x$ 与 $y$ 各自独立施加任意严格单调递增变换（如平移 `+1e12`、缩放 `* 1e160` / `* 1e-180`、立方 `x**3`、指数 `exp`），以及任意排列乱序、同点 $(x, y)$ 原子权重拆分合并、权重统一缩放至极大（`1e306` / `1e308`）或极小（`1e-300` / `1e-320`）、极度集中结组接近退化、混入合法零权离群行、切换布局 1（含 `2**53` 计数）与改变 `shard_rows`（含 `1`、`17`、`2**80`），五项统计量均须准确保持不变。

标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.25 秒、峰值驻留内存不超过 64 MiB，`make asan` 须全程零告警。
