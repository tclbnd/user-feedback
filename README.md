# rankcorr

核算大规模带权非线性秩相关指标：带权 Spearman 秩相关系数（`rho`）、带结组修正的带权 Somers' $D(Y \mid X)$（`somers_d`）、有效样本总权重和（`effective_weight`）、唯一正权点对数（`unique_pairs`）以及 $X$ / $Y$ 秩次结组修正系数（`tie_correction_x`、`tie_correction_y`）。需要 Python 3.9+、支持 C11 的编译器、POSIX 系统与 make。

```sh
make test
python3 -B rankcorr.py audit examples/sample.bin
python3 -B rankcorr.py gen readings.bin --rows 500000
python3 -B rankcorr.py bench readings.bin
make asan
```

## 输入

二进制文件采用小端格式。24 字节文件头 `<8sQQ` 依次为魔数 `RKCR01\0\0`、记录数 `n` 与布局编号（`0` 或 `1`）。每条记录 24 字节：布局 0 为 `<ddd`（`x, y, weight`），布局 1 为 `<ddQ`（`x, y` 与不超过 `2**53` 的整数权重计数）。文件必须非空、总字节长度严格等于 `24 + 24n` 且 `n >= 1`。

Python 接口 `audit(flat_rows, *, shard_rows=4096)` 接收平铺 `(x, y, weight)` 序列、`array('d')` 或迭代器，`audit_file(path, *, shard_rows=4096)` 通过 POSIX `mmap` 零拷贝读取二进制文件（不得在 Python 侧整块 `read()` 解包或 C 侧整块 `fread` 拷贝）。`shard_rows` 为任意正整数（含超出 64 位无符号整数上限的大整数）。所有记录（含零权行）的 `x, y, weight` 均须有限且 `weight >= 0.0`（`-0.0` 在 `x, y, weight` 中均视同 `+0.0`，拒绝任何严格负权重、非有限值以及布局 1 中大于 `2**53` 的计数），且至少包含 1 条正权记录；拒绝 `bool` 与字符串。非法输入抛出 `ValueError`，IO 错误抛出 `OSError`；命令行失败输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

仅取正权记录（`weight > 0`），将 `-0.0` 规范化为 `+0.0`，先合并具有完全相同 `(x, y)` 的正权记录得到 `unique_pairs` 个唯一观测点对，记其合并后的总有效权重和为：
$$W = \sum_{i: w_i > 0} w_i > 0$$
若 $W$ 溢出超出有限 binary64 范围，则明确拒绝并抛出 `ValueError`。

定义每个唯一正权点对的归一化概率质量 $p_j = w_j / W$（$\sum_j p_j = 1$）。记 $X$ 边际分布在严格递增唯一值 $u_1 < u_2 < \dots < u_r$ 上的结组概率质量为 $a_1, \dots, a_r$（$\sum_k a_k = 1$），$Y$ 边际分布在严格递增唯一值 $v_1 < v_2 < \dots < v_s$ 上的结组概率质量为 $b_1, \dots, b_s$（$\sum_l b_l = 1$）。

1. **秩次结组修正系数**：
   $$\text{tie\_correction\_x} = 1 - \sum_{k=1}^{r} a_k^3 \in [0, 1), \qquad \text{tie\_correction\_y} = 1 - \sum_{l=1}^{s} b_l^3 \in [0, 1)$$
   当 $X$（或 $Y$）在正权记录上全恒定（$r = 1$ 或 $s = 1$）时，对应结组修正系数精确为 `0.0`。

2. **带权 Spearman 秩相关系数 `rho`**：
   采用测度口径的归一化带权中秩（weighted mid-rank）：
   $$R_x(u_k) = \sum_{j < k} a_j + \frac{1}{2} a_k, \qquad R_y(v_l) = \sum_{j < l} b_j + \frac{1}{2} b_l$$
   其带权均值恒为 $\frac{1}{2}$，中心化中秩为 $c_x(u_k) = R_x(u_k) - \frac{1}{2} = \frac{1}{2}\bigl(\sum_{j < k} a_j - \sum_{j > k} a_j\bigr)$、$c_y(v_l) = \frac{1}{2}\bigl(\sum_{j < l} b_j - \sum_{j > l} b_j\bigr)$，精确带权方差满足：
   $$\operatorname{Var}_w(R_x) = \sum_{k=1}^{r} a_k c_x(u_k)^2 = \frac{1}{12}\text{tie\_correction\_x}, \qquad \operatorname{Var}_w(R_y) = \sum_{l=1}^{s} b_l c_y(v_l)^2 = \frac{1}{12}\text{tie\_correction\_y}$$
   当 $r \ge 2$ 且 $s \ge 2$ 时：
   $$\text{rho} = \frac{\sum_{j} p_j \, c_x(x_j) \, c_y(y_j)}{\sqrt{\operatorname{Var}_w(R_x)} \cdot \sqrt{\operatorname{Var}_w(R_y)}} \in [-1, 1]$$
   若正权记录上 $X$ 全恒定（$r = 1$）或 $Y$ 全恒定（$s = 1$），则返回 `null`（Python `None`）。等权样本下该定义与带结组中秩经典 Spearman $\rho$ 精确一致。

3. **带结组修正的带权 Somers' $D(Y \mid X)$ `somers_d`**：
   在所有有序对 $(i, j)$ 上定义归一化同序质量、异序质量与 $X$ 非结组对总质量：
   $$P = \sum_{(x_i - x_j)(y_i - y_j) > 0} p_i p_j, \qquad Q = \sum_{(x_i - x_j)(y_i - y_j) < 0} p_i p_j, \qquad D_x = \sum_{x_i \neq x_j} p_i p_j = 1 - \sum_{k=1}^{r} a_k^2$$
   等价于原权重口径下的 $\frac{P_w - Q_w}{W^2 - \sum_{k=1}^{r} W_{x=u_k}^2}$。
   - 若 $r = 1$（正权 $X$ 全恒定，$D_x = 0$），`somers_d` 返回 `null`（Python `None`）；
   - 若 $r \ge 2$ 且 $s = 1$（$X$ 不恒定而 $Y$ 全恒定），因 $D_x > 0$ 且 $P = Q = 0$，`somers_d` 精确返回 `0.0`；
   - 若 $r \ge 2$ 且 $s \ge 2$，则 $\text{somers\_d} = (P - Q) / D_x \in [-1, 1]$。等权样本下该定义与经典带结组 Somers' $D(Y \mid X)$ 精确一致。

例如 3 条等权记录 `(0, 0, 1), (0, 1, 1), (1, 1, 1)`：有 `unique_pairs = 3`、`effective_weight = 3.0`、$a = (2/3, 1/3)$、$b = (1/3, 2/3)$，得 `tie_correction_x = 2/3`、`tie_correction_y = 2/3`、`rho = 0.5`、`somers_d = 0.5`。

成功结果包含 `ok: true`、`n`、`positive`、`unique_pairs`、`effective_weight`、`rho`、`somers_d`、`tie_correction_x` 与 `tie_correction_y`。

## 不变量、数值稳定性与规模目标

- **严格单调递增变换不变性**：对 $x$ 或 $y$ 分别施加任意严格单调递增变换（平移、乘正因子、立方、指数等，含 `±1e308` 与次正规数 `±1e-320`），`unique_pairs`、`effective_weight`、`rho`、`somers_d`、`tie_correction_x`、`tie_correction_y` 均严格不变；对 $x$ 或 $y$ 单侧取反时 `rho` 与 `somers_d` 精确反号。
- **极大权重动态范围与防相消**：支持权重横跨 `1e-150` 到 `1e+150` 共存于同一批数据、全体极高权重（`1e200`）、全体极低/次正规权重（`1e-200`、`1e-320`）以及主结组权重占绝对优势的极度失衡分布；内部须通过精确二进制指数重标定（`ilogb`/`scalbn` 或 `frexp`/`ldexp`）、补偿累加与防相消公式避免权重乘积溢出/下溢与结组分母灾难性抵消。
- **原子拆分、乱序、负零结组与零权过滤**：任意同 `(x, y)` 正权记录拆分权重（含大权与多条极小权重混合拆分）并打乱顺序、将 `+0.0` 与 `-0.0` 混排、混入极端坐标的合法零权离群行、切换布局 1（含 `2**53` 计数）及任意正整数 `shard_rows`（含 `1`、`17`、`2**80`），相关统计量与 `unique_pairs`、`effective_weight` 严格保持不变。
- **性能与原生安全**：须采用 $O(n \log n)$ 秩次归并 / Fenwick 树算法与 C11 零拷贝 `mmap` 读盘。标准五十万行数据（由 `gen` 生成）端到端耗时上限为 0.40 秒、进程峰值驻留内存不超过 64 MiB，`make asan`（ASan + UBSan）须全程零告警。
