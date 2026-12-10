# lmomentstat

核算一维带权样本的精确概率加权矩与 L-矩（`l1`, `l2`, `l_skew`, `l_kurt`）。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B lmomentstat.py audit examples/sample.bin
python3 -B lmomentstat.py gen readings.bin --rows 500000
python3 -B lmomentstat.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `LMOM01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 16 字节：布局 0 为 `<dd`（读数、浮点权重），布局 1 为 `<dQ`（读数、不超过 `2**53` 的整数权重计数）。文件字节长度必须严格等于 `24 + 16n`。

Python 接口 `audit(flat_rows, *, shard_rows=4096)` 接收按 `(value, weight)` 平铺的一维实数序列或迭代器，`audit_file(path, *, shard_rows=4096)` 读取二进制文件。`shard_rows` 为任意正整数；读数与权重必须有限且权重非负，零权行同样校验读数合法性但不参与统计，全体记录至少有一行正权重；不接受 `bool` 或字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

将全部正权记录按读数合并为有序原子 $(x_k, p_k)$（$p_k = w_k / \sum w$），令经验分布左/右累积质量 $F_k^- = \sum_{j<k} p_j$、$F_k^+ = F_k^- + p_k$，在 $[0,1]$ 上按精确阶梯分位数函数 $Q(u)$ 定义概率加权矩：

$$b_r = \int_0^1 u^r Q(u)\,du = \sum_k x_k \frac{(F_k^+)^{r+1} - (F_k^-)^{r+1}}{r+1}, \quad r=0,1,2,3$$

对应前四阶 L-矩与无量纲 L-矩比：
- `l1` $= b_0$（带权均值）；
- `l2` $= 2b_1 - b_0$（带权 L-尺度，恒非负）；
- `l_skew` $= (6b_2 - 6b_1 + b_0) / l_2$，即 $\tau_3 \in [-1, 1]$；
- `l_kurt` $= (20b_3 - 30b_2 + 12b_1 - b_0) / l_2$，即 $\tau_4 \in [-0.25, 1]$。

全部正权读数相等（`l2 == 0`）时，`l_skew` 与 `l_kurt` 返回 `null`。成功结果另含 `ok: true`、总行数 `n` 与正权行数 `positive`。

## 不变量与规模目标

全体读数平移 `d` 时 `l1` 增 `d`、其余三项不变；全体读数乘有限非零尺度 `s` 时 `l1` 乘 `s`、`l2` 乘 `|s|`、`l_skew` 乘 `sign(s)`、`l_kurt` 不变。权重统一乘任意正倍率、调换记录顺序、改变 `shard_rows`、拆分或合并同值权重原子、加入合法零权离群值以及切换两种记录布局，均不改变四项结果。读数量级达 `1e160`、`1e-180` 或跨正负 `-1e308..1e308`，最大权重达 `1e308` 时上述不变量同样成立；若最终 `l1` 或 `l2` 溢出有限双精度则明确拒绝。

标准五十万行数据（由 `gen` 生成）的端到端打开与核算耗时上限为 0.14 秒、峰值驻留内存不超过 48 MiB，`make asan` 须全程零告警。
