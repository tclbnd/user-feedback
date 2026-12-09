# betastat

核算基准和组合的带权总体统计。需要 Python 3.9+、支持 C11 的 GCC 或 Clang、make 及 POSIX 系统。

```sh
make test
python3 -B betastat.py audit examples/sample.bin
python3 -B betastat.py gen returns.bin --rows 500000 --layout 0
python3 -B betastat.py bench returns.bin --shard-rows 4096
make asan
```

## 输入与接口

`audit(rows, *, shard_rows=4096)` 接收平铺的 `(bench, port, weight)` 序列或迭代器。`audit_file(path, *, shard_rows=4096)` 读取普通二进制文件。文件在核算期间应保持不变。`shard_rows` 为正整数。每一行的三个字段均须是有限数值，权重非负，并且至少有一行正权重。零权行也须先通过字段校验。Python 接口拒绝布尔值和字符串。

文件采用小端格式。24 字节头 `<8sQQ` 依次为魔数 `BETA01\0\0`、总行数和布局编号。每行 24 字节，文件长度必须恰好为 `24 + 24 × 总行数`。

| 布局 | 记录格式 | 字段 |
| --- | --- | --- |
| 0 | `<ddd` | 基准收益、组合收益、浮点权重 |
| 1 | `<ddQ` | 基准收益、组合收益、无符号整数计数，计数上限含 `2**53` |

格式、字段或参数错误抛出 `ValueError`，读取错误抛出 `OSError`。命令行核算失败时输出 `{"ok":false,"error":"..."}` 并退出 1。

## 统计口径

只用正权行。令 `W = Σwᵢ`，`μ_b = Σ(wᵢ bᵢ) / W`，`μ_p = Σ(wᵢ pᵢ) / W`，`dᵢ = pᵢ − bᵢ`，`mean_d = Σ(wᵢ dᵢ) / W`。

- `beta = s_bp / s_bb`。总体带权协方差和方差分别为 `s_bp = Σ[wᵢ (bᵢ − μ_b)(pᵢ − μ_p)] / W` 和 `s_bb = Σ[wᵢ (bᵢ − μ_b)²] / W`。当 `s_bb = 0` 时返回 `null`。
- `alpha = μ_p − beta × μ_b`。当 `beta` 为 `null` 时同样返回 `null`。平移 `t` 后 `alpha` 变为 `alpha + (1 − beta) × t`，`beta = 1` 时不变。
- `tracking_error = √(Σ[wᵢ (dᵢ − mean_d)²] / W)`。由各行配对差值的总体离散度计算，不经过 `E[d²] − E[d]²` 的形式，因此高基线下仍保留可表示的配对微差；只有配对差值确实全等时 `tracking_error` 才为零。
- `info_ratio = mean_d / tracking_error`。当 `tracking_error` 为零时返回 `null`；`tracking_error` 非零但极小时仍给出比值。
- `downside_beta` 使用严格满足 `bᵢ < μ_b` 的正权行，在该子集内重新计算权重、均值、基准方差和协方差。当子集为空或子集基准方差为零时返回 `null`。比较以输入所表示的值与总体带权基准均值为准；恰好落在 `μ_b` 上的样本（含编码后正好等于均值者）不计入子集。

内部核算在平移与缩放的坐标系中进行：以样本中最小的基准值与组合值为参考点，反向按 2 的幂归一，并用双精度双项（double-double）补偿求和。因此公共基线平移、固定超额叠加、两列同步比例缩放、极大或极小计量单位、横跨正负的宽跨度、极大权重单位都不会改变 `beta`、`tracking_error`、`info_ratio` 与 `downside_beta` 的数值口径；`alpha` 按上式随平移线性变化。

成功结果还有 `ok: true`、总行数 `n` 和正权行数 `positive`。各非空统计以双精度返回。超出有限双精度范围的统计应报错。平移和换算的不变量按实际写入的双精度值核对，输入编码时已发生的舍入会影响结果。

浮点权重布局与等价整数计数布局共享同一数值路径；调整 `shard_rows`、重排记录、把一个权重拆成同点上的多个行合入，结果都不变。混入合法零权离群行只影响 `n`，不影响任何统计。

## 性能

`make bench` 构造并核算五十万行。生成时间不计入核算耗时。`bench` 额外报告从打开输入到取得结果的耗时 `seconds` 和进程峰值驻留字节 `rss_bytes`。限值分别为 0.14 秒和 48 MiB。文件核算须由 C11 原生代码零拷贝处理。`make asan` 的地址与未定义行为诊断须零告警。
