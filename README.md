# evtstat

面向正峰值的带权超阈值分析。构建需要 Python 3.9+、支持 C11 的 Clang 或 GCC、POSIX 文件接口和 make。

```sh
make test
python3 -B evtstat.py gen peaks.bin --rows 200 --seed 114
python3 -B evtstat.py audit peaks.bin --tail-fraction 0.05 --return-period 100
make bench
make asan
make clean
```

## Input

小端二进制文件有 24 字节文件头 `<8sQQ`，依次为魔数 `EVT001\0\0`、记录数 `n`（正数）、保留字段（固定为 0）。恰有 `n` 条 `<dd` 记录，每条是 `(value, weight)`。拒绝截断或尾随数据。拒绝非有限值、非正观测、负权重和全零权重。零权行本身必须合法，在所有数学计算中忽略。

- `audit(flat_rows, *, tail_fraction=0.05, return_period=100.0, shard_rows=4096)` 接受正偶数长度的平铺数值序列或 `array('d')`。
- `audit_file(path, *, tail_fraction=0.05, return_period=100.0, shard_rows=4096)` 接受上述文件。
- `tail_fraction=f` 必须有限且 `0 < f < 1`，`return_period=T` 必须有限且 `T > 1`，`shard_rows` 是任意正整数。参数不接受布尔值。分片只影响输入批次。
- 非法输入抛出 `ValueError`，文件系统错误可抛出 `OSError`。命令行返回 `{"ok":false,"error":"..."}` 并退出 1。

## Output

成功返回字典或一个同结构的 JSON 对象，包含 `ok: true`、总行数 `n`、正权行数 `positive` 及下列统计量。

记正权行的总权重为 `W`。对任意尾部比例 `p`，阈值 `U(p)` 是满足「严格大于该值的权重 < pW，并且大于或等于该值的权重 >= pW」的观测值。若累计权重恰好等于目标，则阈值是刚满足目标的那组观测值。对 `u = U(f)`，严格大于 `u` 的观测纳入全部原权重，低于 `u` 的权重计为零。阈值处并列的全部观测共享同一个纳入比例，使有效尾重恰为 `fW`。记归一化尾部权重为 `a_i`，即纳入权重除以 `fW`。

- `threshold` 为 `u`。
- `mean_excess` 为 `e = Σ a_i (x_i - u)`，求和只含纳入尾部的观测。
- `excess_ratio` 为 `e/u`。
- `hill` 为 `M₁ = Σ a_i ln(x_i/u)`。记 `M₂ = Σ a_i ln(x_i/u)^2`。
- `moment` 为德克斯、艾因马尔与德哈恩形状估计 `M₁ + 1 - 1/[2(1 - M₁²/M₂)]`。若 `M₂=0` 或对数超额的尾部方差为零，则为 `null`。
- `pickands` 为 `ln((U(f/4) - U(f/2)) / (U(f/2) - u)) / ln(2)`。两个间距必须都严格为正，否则为 `null`。
- `return_level` 是给定尾部质量下概率 `1 - 1/T` 的条件回归水平。若 `e=0`，返回 `u`。否则以 `ξ = moment` 及尺度 `σ = e(1 - ξ)` 定义广义帕累托尾部。若 `ξ` 不存在或 `ξ >= 1`，返回 `null`。`ξ = 0` 时回归水平为 `u + σ ln(T)`，其余为 `u + σ (T^ξ - 1)/ξ`。

全常量正样本的超额均值、超额比和 Hill 指数为 0，两个形状估计为 `null`，回归水平等于阈值。有限的数学结果超出 float64 上限时拒绝该输入，低于最小可表示正数的结果按 float64 规则舍入。统一倍乘正权重时所有统计量不变。统一正尺度缩放观测时，阈值、超额均值和回归水平按比例缩放，无量纲指标不变。换序、分片和增加合法零权行不改变统计量（总行数仍反映输入）；浮点结果按数值误差比较，阈值仍取原观测值。受输入倍率舍入影响，累计权重与目标相差至多约四倍浮点相对精度时，按达到目标处理。

## Benchmark

`make bench` 生成 500,000 行固定种子 114 的样本。非零峰值含广义帕累托型重尾与并列的整数峰值。输出包含 `seconds` 和 `rss_bytes`。时限 0.16 秒，从开始打开输入起计，覆盖文件校验、读取和全部统计计算。驻留内存峰值上限 48 MiB，计量覆盖完整审计进程。样本生成与结果打印在计时区间外。`make asan` 在原生路径上运行地址与未定义行为诊断，要求零告警。
