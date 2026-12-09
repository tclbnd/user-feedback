# isostat

核算大规模带权单调非递减保序回归（Pool Adjacent Violators, PAV）校准结果：严格递增分段块数（`blocks`）、带权均方根残差（`rmse`）、拟合决定系数（`r2`）及拟合首尾值（`fit_min`、`fit_max`）。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B isostat.py audit examples/sample.bin
python3 -B isostat.py gen readings.bin --rows 500000
python3 -B isostat.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `ISOR01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：布局 0 为 `<ddd`（`x, y, weight`），布局 1 为 `<ddQ`（`x, y` 与不超过 `2**53` 的整数权重计数）。文件字节长度必须严格等于 `24 + 24n`。

Python 接口 `audit(flat_rows, *, shard_rows=4096)` 接收平铺 `(x, y, weight)` 序列或迭代器，`audit_file(path, *, shard_rows=4096)` 读取二进制文件。`shard_rows` 为任意正整数；所有记录（含零权行）的 `x, y, weight` 均须有限且权重非负，全体至少有一行正权重；拒绝 `bool` 与字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权行。寻求在 $x$ 上单调非递减的拟合函数 $\hat{y} = f(x)$（所有具有相同 $x$ 的正权行共享同一拟合值 $f(x)$），最小化带权残差平方和 $\text{SSE} = \sum w_i (y_i - f(x_i))^2$：
- `blocks`：最终保序拟合值**严格递增**的常值分段数（相邻均值相等的块合为同一段）；
- `rmse` $= \sqrt{\text{SSE} / W}$，其中 $W = \sum w_i > 0$；
- `r2` $= 1 - \text{SSE} / \text{SST}$，其中 $\text{SST} = \sum w_i (y_i - \bar{y})^2$；当 $\text{SST} = 0$（全部正权 $y_i$ 相等）时返回 `null`；
- `fit_min`、`fit_max`：分别为最优保序拟合的最小值（首段均值）与最大值（末段均值）。

成功结果另含 `ok: true`、总行数 `n` 与正权行数 `positive`。

## 不变量与规模目标

对 $x$ 施加任意严格单调递增变换（如平移、正缩放、立方等）不改变五项统计量；对 $y$ 整体平移 $c$ 时 `fit_min`、`fit_max` 增加 $c$，`blocks`、`rmse`、`r2` 不变；对 $y$ 整体乘正尺度 $s > 0$ 时 `rmse`、`fit_min`、`fit_max` 乘 $s$，`blocks`、`r2` 不变；同点拆分合并、同 $x$ 不同 $y$ 结组顺序调换、整体记录乱序、改变 `shard_rows`、权重乘正倍率、加入合法零权离群行与切换布局均不改变五项统计量。

目标值叠加高基线（如 `+1e9`）、处于极端量级（`1e160`、`1e-180` 或跨正负 `-1e308..1e308`）及最大权重达 `1e308` 时上述口径与不变量均须准确保持；最终统计超出有限双精度时明确拒绝。标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.18 秒、峰值驻留内存不超过 64 MiB，`make asan` 须全程零告警。
