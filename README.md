# demingstat

核算两列带权配对读数的正交误差变量回归。需要 Python 3.9+、支持 C11 的 Clang 或 GCC、POSIX 系统及 make。

```sh
make test
python3 -B demingstat.py audit examples/pairs.bin
python3 -B demingstat.py gen readings.bin --rows 500000
python3 -B demingstat.py bench readings.bin
make asan
```

## 输入

二进制文件全部采用小端格式。24 字节文件头为 `<8sQQ`，依次是魔数 `DEMG01\0\0`、行数 `n` 与记录布局编号。布局 0 的行是 `<ddd`，布局 1 的行是 `<ddQ`。两种布局每行均为 24 字节，字段依次是第一轴读数、第二轴读数与权重；布局 1 的权重是不超过 `2**53` 的整数计数。文件大小须恰为 `24 + 24n`。

`audit(flat_rows, *, variance_ratio=1.0, shard_rows=4096)` 接受按三元组平铺的一维数值序列或迭代器，`audit_file(path, *, variance_ratio=1.0, shard_rows=4096)` 接受上述文件。`variance_ratio` 即下文的 `λ`，须是有限正数；`shard_rows` 是任意正整数。两轴读数必须有限，权重有限且非负，零权重行的字段同样须合法，全体记录至少有一行正权重。接口中的布尔值和数字文本不视为数值。无效输入抛出 `ValueError`，文件系统错误抛出 `OSError`。命令行失败输出含 `ok: false` 和 `error` 的对象并退出 1。

## 统计口径

求和只取正权重行。记 `W = Σwᵢ > 0`、`x̄ = Σwᵢxᵢ / W`、`ȳ = Σwᵢyᵢ / W`，中心二阶矩为 `Sxx = Σwᵢ(xᵢ − x̄)²`、`Syy = Σwᵢ(yᵢ − ȳ)²`、`Sxy = Σwᵢ(xᵢ − x̄)(yᵢ − ȳ)`。拟合在 `λ` 加权的正交意义下取 `Σwᵢ[λ(xᵢ − Xᵢ)² + (yᵢ − a − bXᵢ)²]` 的最小值，其中 `Xᵢ` 是第 `i` 行在直线上的投影横坐标。

- `slope` 是 `b = (Syy − λSxx + √((Syy − λSxx)² + 4λSxy²)) / (2Sxy)`，`intercept` 是 `a = ȳ − b·x̄`。
- `orth_rmse` 是上述最小值除以 `W` 后开方，即 `√(λ(Syy − 2bSxy + b²Sxx) / ((λ + b²)·W))`。
- `pearson_r` 是 `Sxy / √(Sxx·Syy)`，裁剪到 `[-1, 1]`；`Sxx` 或 `Syy` 为零时为 `null`。
- `var_explained` 是 `1 − μ₋/μ₊`，裁剪到 `[0, 1]`。`μ₋ ≤ μ₊` 是对称矩阵 `[[λSxx, √λ·Sxy], [√λ·Sxy, Syy]]` 的两个特征值。

正权重行全部重合时五项统计量均为 `null`。`Sxy = 0` 且 `λSxx ≤ Syy` 时最优方向竖直或不唯一，此时 `slope`、`intercept`、`orth_rmse` 与 `var_explained` 为 `null`，`pearson_r` 在两轴都有跨度时为 `0.0`。成功结果另含 `ok: true`、总行数 `n` 与正权重行数 `positive`。

## 不变量

两轴各自平移 `dx` 与 `dy` 时 `slope`、`orth_rmse`、`pearson_r`、`var_explained` 不变，`intercept` 变为 `a + dy − b·dx`。两轴同乘有限非零尺度 `s` 时 `slope`、`pearson_r`、`var_explained` 不变，`intercept` 乘 `s`，`orth_rmse` 乘 `|s|`。第一轴乘 `s > 0`、第二轴乘 `t > 0` 且 `λ` 同时乘 `t²/s²` 时 `slope` 乘 `t/s`，`intercept` 与 `orth_rmse` 乘 `t`，另两项不变。权重整体乘任意正倍率、记录换序、改分片大小、改记录布局或加入合法零权重行，五项统计量都不变。

读数量级达到 `1e160` 或 `1e-180`、最大权重达到 `1e308` 时上述约定同样成立；约定在读数经过输入浮点舍入后仍能表示相应变化的范围内比较这些不变量。`λSxx` 与 `Syy` 之比超出 `2**500` 时按误差全部落在单轴上的极限口径给出，相对偏差不超过 `2**-500`。结果采用二进制双精度，任何统计量落到有限范围之外时明确拒绝。

## 规模约定

标准输入固定五十万行，由上面的 `gen` 命令生成。打开数据到完整结果返回的时间上限为 0.14 秒，进程峰值驻留内存不超过 48 MiB。`bench` 另输出 `seconds` 和 `rss_bytes`。原生地址与未定义行为诊断要求零告警。
