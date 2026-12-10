# distcmp

核算大规模带权双样本经验分布距离指标：带权双样本 Kolmogorov-Smirnov 统计量（`ks_stat`）、首次达到最大偏差的临界坐标（`ks_at`）、临界坐标处有向偏差（`ks_signed`）、带权双样本 Wasserstein-1 (Earth Mover's) 距离（`w1_distance`）、按全局值域归一化的尺度不变距离（`w1_normalized`）、两组有效权重和（`weight_0`、`weight_1`）及合并后的唯一正权支撑点数（`unique_points`）。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B distcmp.py audit examples/sample.bin
python3 -B distcmp.py gen readings.bin --rows 500000
python3 -B distcmp.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `DCMP01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：
- 布局 `0` 为 `<ddd`（`value, weight, group`，其中 `group` 须精确为 `0.0`（含 `-0.0`）或 `1.0`）；
- 布局 `1` 为 `<ddQ`（`value, weight` 为双精度浮点，`group` 为 `0` 或 `1` 的 64 位无符号整数）。

文件必须非空、总字节长度严格等于 `24 + 24n` 且 `n >= 1`。

Python 接口 `audit(rows, *, shard_rows=4096)` 同时接收平铺 `(value, weight, group)` 序列、`array('d')`、扁平迭代器或由 `(value, weight, group)` 三元组构成的序列/迭代器；`audit_file(path, *, shard_rows=4096)` 通过 POSIX `mmap` 零拷贝映射二进制文件并按 `shard_rows` 分片扫描校验（不得在 Python 侧整块 `read()` 解包或在 C 侧整块 `fread` 拷贝）。`shard_rows` 为任意正整数（含超出 64 位无符号整数上限的大整数）。

全量记录（含零权记录）均须满足：`value` 有限、`weight` 有限且 `weight >= 0.0`（`-0.0` 在 `value`、`weight`、`group` 中均视同 `+0.0`）、`group` 精确属于 `{0, 1}`，且组 `0` 与组 `1` 各自至少包含 1 条正权记录；拒绝 `bool`、字符串、`bytes` 及任何非法参数类型。非法输入或畸形文件抛出 `ValueError`；当输入合法但总权重和（`weight_0` / `weight_1`）或真实 `w1_distance` 超出有限 binary64 范围（`> DBL_MAX`）时精确抛出 `OverflowError`（而非静默返回 `Inf` 或 `NaN`）；文件系统或内存错误抛出 `OSError`。命令行失败统一输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权记录（`weight > 0`），将 `-0.0` 规范化为 `+0.0`，按 `value` 升序排列并严格合并相同坐标上的全部记录（含同组内重复坐标及跨组共享坐标），得到严格递增的唯一有序支撑点：
$$x_1 < x_2 < \dots < x_k \quad (k = \text{unique\_points} \ge 1)$$
记支撑点 $x_i$ 上组 `0` 与组 `1` 的合并正权重分别为 $a_i \ge 0$、$b_i \ge 0$（满足 $a_i + b_i > 0$），两组有效权重和分别为：
$$W_0 = \sum_{i=1}^{k} a_i > 0, \qquad W_1 = \sum_{i=1}^{k} b_i > 0$$
若 $W_0$ 或 $W_1$ 溢出超出有限 binary64 范围，返回 `OverflowError`。

定义各组归一化概率质量与右连续经验累积分布函数（阶跃函数在坐标 $x_i$ 处必须先合并该点全部两组权重增量后再求差）：
$$p_i = \frac{a_i}{W_0}, \quad q_i = \frac{b_i}{W_1}, \qquad F_0(x_i) = \sum_{j=1}^{i} p_j, \quad F_1(x_i) = \sum_{j=1}^{i} q_j$$
记每个支撑点上的分布差 $D(x_i) = F_0(x_i) - F_1(x_i) \in [-1, 1]$（在 $x_k$ 处恒有 $F_0(x_k) = F_1(x_k) = 1, D(x_k) = 0$；对右半段恒有精确后缀生存函数恒等式 $D(x_i) = S_1(x_i) - S_0(x_i)$，其中 $S_g(x_i) = \sum_{j=i+1}^{k} p^{(g)}_j$）。

1. **带权双样本 Kolmogorov-Smirnov 统计量与临界点（最小坐标确定性规则）**：
   $$\text{ks\_stat} = \sup_{x \in \mathbb{R}} |F_0(x) - F_1(x)| = \max_{1 \le i \le k} |D(x_i)| \in [0, 1]$$
   令 $i^* = \min \{ i \in \{1, \dots, k\} : |D(x_i)| = \text{ks\_stat} \}$ 为按坐标升序首次达到最大绝对偏差的支撑点下标：
   $$\text{ks\_at} = x_{i^*}, \qquad \text{ks\_signed} = D(x_{i^*}) = F_0(x_{i^*}) - F_1(x_{i^*}) \in [-1, 1]$$
   当多个支撑点（包括正负等幅，如 $+0.5$ 与 $-0.5$）同时达到最大绝对偏差时，统一取最小坐标 $x_{i^*}$ 及其有向偏差；当两组分布完全相同或 $k = 1$ 时，`ks_stat = 0.0`、`ks_signed = 0.0`、`ks_at = x_1`。

2. **带权双样本 Wasserstein-1 (Earth Mover's) 距离与归一化距离**：
   - 当 $k = 1$（所有正权记录退化为单一坐标点 $x_1$）时：`w1_distance = 0.0`、`w1_normalized = 0.0`；
   - 当 $k \ge 2$ 时：
     $$\text{w1\_distance} = \int_{-\infty}^{+\infty} |F_0(x) - F_1(x)|\,dx = \sum_{i=1}^{k-1} |D(x_i)| \cdot (x_{i+1} - x_i)$$
     $$\text{w1\_normalized} = \frac{\text{w1\_distance}}{x_k - x_1} \in [0, 1]$$
   若样本坐标横跨极大区间（如 `-1.2e308` 到 `+1.2e308`）导致直接计算 $x_{i+1} - x_i$ 或 $x_k - x_1$ 溢出为 `Inf`，内部须通过安全二分缩放或范围重标定计算；只要真实 $\text{w1\_distance} \le \text{DBL\_MAX}$，即须精确返回有限的 `w1_distance` 与 `w1_normalized`；仅当真实 $\text{w1\_distance} > \text{DBL\_MAX}$ 时精确抛出 `OverflowError`。

例如 4 条等权记录 `(1, 1, 0), (2, 1, 0), (3, 1, 1), (4, 1, 1)`：有 `unique_points = 4`、`weight_0 = 2.0`、`weight_1 = 2.0`、$D = (0.5, 1.0, 0.5, 0.0)$，得 `ks_stat = 1.0`、`ks_at = 2.0`、`ks_signed = 1.0`、`w1_distance = 2.0`、`w1_normalized = 2/3`。

成功结果包含 `ok: true`、`n`、`positive`、`unique_points`、`weight_0`、`weight_1`、`ks_stat`、`ks_at`、`ks_signed`、`w1_distance` 与 `w1_normalized`。

## 不变量、数值稳定性与规模目标

- **极大坐标跨度防减法溢出与次正规跨度保护**：横跨 `-1.2e308` 到 `+1.2e308` 且真实 `w1_distance` 有限时须精确返回有限 `w1_distance` 与 `w1_normalized`；真实 `w1_distance > DBL_MAX` 时须抛出 `OverflowError` 而非返回 `Inf`/`NaN`；全坐标处于次正规尺度（如 `±1e-320`）时 `w1_normalized` 与 `w1_distance` 须通过重标定防下溢失真。
- **跨数百数量级权重与防右尾相消**：组 `0` 与组 `1` 权重可各自处于 `1e200`、`1e-200` 或次正规 `1e-320` 量级，同组内可同时包含 `1e150` 与 `1e-150` 或 `1.0` 与 `4000` 条 `1e-12` 碎权重；内部须按组独立做精确二进制指数重标定（`ilogb`/`scalbn`）、Neumaier 补偿累加及前缀/后缀双向扫描消除溢出、下溢、大数吃小数与右尾灾难性抵消。
- **同坐标严格合并与双样本不变量**：同坐标跨组/同组记录及 `-0.0/+0.0` 严格合并；满足平移不变性（$x \to x + c$）、正仿射缩放协变性（$x \to ax + b, a > 0$ 时 `ks_stat`/`w1_normalized` 不变、`w1_distance` 放大 $a$ 倍、`ks_at` 映射为 $a\cdot\text{ks\_at} + b$）、样本组互换对称性（$0 \leftrightarrow 1$ 时 `ks_stat`/`ks_at`/`w1_distance`/`w1_normalized` 不变、`ks_signed` 精确反号、`weight_0`/`weight_1` 互换）、单组权重齐次缩放不变性、原子权重拆分与乱序不变性、零权离群行隔离与双布局/任意 `shard_rows` 一致性。
- **性能与原生安全**：须采用 C11 零拷贝 `mmap` 读盘与 $O(n \log n)$ 原地排序线性扫描。标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.40 秒、进程峰值驻留内存不超过 64 MiB，`make asan`（ASan + UBSan）须全程零告警。
