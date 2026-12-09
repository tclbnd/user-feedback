# expreg

核算大规模带权非对称 Expectile 尾部风险线性回归结果：最优回归斜率（`slope`）、截距（`intercept`）、归一加权非对称均方根损失（`expectile_loss`）、非对称伪决定系数（`pseudo_r2`）以及最终最优直线之上正权占比（`upper_weight_share`）。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B expreg.py audit examples/sample.bin
python3 -B expreg.py audit examples/sample.bin --tau 0.85
python3 -B expreg.py gen readings.bin --rows 500000
python3 -B expreg.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `EXPR01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：布局 0 为 `<ddd`（`x, y, weight`），布局 1 为 `<ddQ`（`x, y` 与不超过 `2**53` 的整数权重计数）。文件字节长度必须严格等于 `24 + 24n`。

Python 接口 `audit(flat_rows, *, tau=0.9, shard_rows=4096)` 接收平铺 `(x, y, weight)` 序列或迭代器，`audit_file(path, *, tau=0.9, shard_rows=4096)` 读取二进制文件。`tau` 必须为严格位于 `(0, 1)` 内的有限实数（默认 `0.9`）；`shard_rows` 为任意正整数（含超出 64 位整数上限的大整数）；所有记录（含零权行）的 `x, y, weight` 均须有限且权重非负，正权行至少 2 条且正权行 `x` 不得全部相同；拒绝 `bool` 与字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权行。给定非对称尾部参数 $\tau \in (0, 1)$，寻求唯一全局最优线性函数 $\hat{y} = a x + b$ 最小化严格凸非对称二次损失：
$$L(a, b) = \sum_{i} w_i \cdot \bigl|\tau - \mathbb{I}(y_i < a x_i + b)\bigr| \cdot (y_i - a x_i - b)^2$$
同时求解仅含截距的一维带权 $\tau$-Expectile 位置 $e_\tau(y) = \arg\min_m \sum_i w_i |\tau - \mathbb{I}(y_i < m)|(y_i - m)^2$ 及其最小损失 $L_{\text{null}}$，输出五项精确统计量：
- `slope`：最优非对称线性回归斜率 $a$（原尺度）；
- `intercept`：最优非对称线性回归截距 $b$（原基线与原尺度）；
- `expectile_loss`：归一加权非对称均方根损失 $\sqrt{L_{\text{opt}} / W}$，其中 $W = \sum w_i > 0$；
- `pseudo_r2`：非对称伪决定系数 $1 - L_{\text{opt}} / L_{\text{null}}$；当正权行上 $y_i$ 恒定时返回 `null`；
- `upper_weight_share`：最终最优直线之上（严格满足 $y_i > \hat{y}_i$）的正权占比 $W_{\text{above}} / W$。

成功结果另含 `ok: true`、总行数 `n`、正权行数 `positive` 与当前 `tau`。

## 不变量与规模目标

- 对 $y$ 叠加高基线偏移 $c$（含 `+1e10` 及精确整数 `+2**48`）：`slope`、`expectile_loss`、`pseudo_r2`、`upper_weight_share` 严格不变，`intercept` 精确增加 $c$；
- 对 $x$ 叠加高基线偏移 $d$（含 `+1e10`）：`slope`、`expectile_loss`、`pseudo_r2`、`upper_weight_share` 严格不变，`intercept` 精确减少 $a d$；
- 对 $y$ 乘极端正尺度（`1e160`、`1e-180`）、横跨正负极大范围（`-1e308..1e308`）、权重统一放大（`1e306` / `1e308`）、切换布局 1（含 `2**53` 计数）、任意排列乱序、原子权重拆分合并、混入合法零权离群行、以及改变 `shard_rows`（含 `1`、`17`、`2**80`）均严格保持对应不变量；
- 最终统计量超出有限双精度时明确拒绝。标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.25 秒、峰值驻留内存不超过 64 MiB，`make asan` 须全程零告警。
