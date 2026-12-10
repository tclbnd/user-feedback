# adstat

核算大规模带权双样本经验累积分布的 Kolmogorov-Smirnov 上确界距离、Cramér–von Mises 距离、Anderson–Darling 尾部加权距离、有向符号面积及唯一支点数。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B adstat.py audit examples/sample.bin
python3 -B adstat.py gen readings.bin --rows 500000
python3 -B adstat.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `ADST01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：布局 0 为 `<ddd`（`group, value, weight`），布局 1 为 `<ddQ`（`group, value` 与不超过 `2**53` 的整数权重计数）。文件字节长度必须严格等于 `24 + 24n` 且 `n >= 1`。

Python 接口 `audit(flat_rows, *, shard_rows=4096)` 接收平铺 `(group, value, weight)` 序列或迭代器，`audit_file(path, *, shard_rows=4096)` 读取二进制文件。`shard_rows` 为任意正整数（含超出 64 位无符号整数上限的大整数）。所有记录（含零权行）均须满足：`group` 仅允许精确 `0.0` 或 `1.0`（`-0.0` 视同 `0.0`，拒绝其余一切有限或非有限值）、`value` 有限、`weight` 有限且非负（布局 1 计数 `<= 2**53`），且组 0 与组 1 各自至少有一条正权记录；拒绝 `bool` 与字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权记录，将所有正权记录按 `value` 升序排列并合并具有完全相同 `value` 的记录（`-0.0` 与 `+0.0` 视为相同），得到严格递增的唯一有序支点 $v_1 < v_2 < \dots < v_k$（其中 $k \ge 1$）。记在支点 $v_j$ 上组 0 合并权重为 $a_j \ge 0$、组 1 合并权重为 $b_j \ge 0$，各组总权分别为：
$$W_0 = \sum_{j=1}^{k} a_j > 0, \qquad W_1 = \sum_{j=1}^{k} b_j > 0$$

定义各组归一化概率质量与等权混合概率质量（使用等权混合核，保证组 0、组 1 各自独立缩放总权时所有统计量严格不变）：
$$p_j = \frac{a_j}{W_0}, \qquad q_j = \frac{b_j}{W_1}, \qquad h_j = \frac{p_j + q_j}{2}$$

以及支点处右连续经验累积分布与等权混合累积分布：
$$F_j = \sum_{i=1}^{j} p_i, \qquad G_j = \sum_{i=1}^{j} q_i, \qquad H_j = \frac{F_j + G_j}{2}$$

在 $j = k$ 处恒有 $F_k = G_k = H_k = 1$（贡献为 0）；对 $1 \le j \le k - 1$ 恒有 $0 < H_j < 1$。若 $k = 1$（两组所有正权记录全落在同一支点），四项距离/面积指标均为 `0.0`。五项输出统计量定义为：
- `ks_dist` $= \max_{1 \le j \le k} |F_j - G_j| \in [0, 1]$；
- `cvm_stat` $= \sum_{j=1}^{k-1} h_j (F_j - G_j)^2 \in [0, 1]$；
- `ad_stat` $= \sum_{j=1}^{k-1} \frac{h_j (F_j - G_j)^2}{H_j (1 - H_j)} \in [0, 4]$；
- `signed_area` $= \sum_{j=1}^{k-1} h_j (F_j - G_j) \in [-1, 1]$；
- `unique_values` $= k$（正权记录合并后的唯一 `value` 个数，正整数）。

例如对于 4 条正权记录 `(0, 1, 1), (0, 2, 1), (1, 3, 1), (1, 4, 1)`，有 $k = 4$、$p = (0.5, 0.5, 0, 0)$、$q = (0, 0, 0.5, 0.5)$、$h = (0.25, 0.25, 0.25, 0.25)$、$F - G = (0.5, 1.0, 0.5, 0)$、$H = (0.25, 0.5, 0.75, 1.0)$，得 `unique_values = 4`、`ks_dist = 1.0`、`cvm_stat = 0.375`、`ad_stat = 5/3`、`signed_area = 0.5`。

成功结果另含 `ok: true`、总行数 `n` 与正权行数 `positive`。

## 不变量与规模目标

对所有 `value` 施加任意严格单调递增变换（如 `+1e12`、`* 1e160`、`* 1e-180`、`v**3`、`exp`），对组 0 与组 1 分别独立乘以任意不同正尺度（如组 0 权重 `* 1e306`、组 1 权重 `* 1e-300` 或次正规数 `1e-320`），以及同点权重拆分、任意乱序、极右尾近退化分布、混入合法零权离群行、切换布局 1（含 `2**53` 计数）与改变 `shard_rows`（含 `1`、`17`、`2**80`），五项统计量均须严格保持不变；交换组别 `0 <-> 1` 时四项非负/计数指标不变、`signed_area` 精确反号。

标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.18 秒、峰值驻留内存不超过 64 MiB，`make asan` 须全程零告警。
