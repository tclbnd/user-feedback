# tsaudit

大规模带权时间序列统计审计。使用 Python 3.9+ 标准库和 C11，无第三方依赖。

## 构建与命令

```sh
make
make test
make asan
python3 -B tsaudit.py gen <out.bin> --rows N --period P --seed S [--offset O] [--scale K] [--weight-scale WS] [--trend T]
python3 -B tsaudit.py audit <spec.json>
python3 -B tsaudit.py bench --rows 300000 --period 24
```

`make` 生成共享库 `libtscore.dylib`。`make asan` 编译并运行带 AddressSanitizer 和 UndefinedBehaviorSanitizer 的原生程序 `tscore_asan`。`make bench` 等价于上述标准基准命令。

## 数据格式

文件由 24 字节头和连续的定长记录构成。文件头依次为 8 字节魔数 `TSER0001` 和两个有符号小端 int64 `(length, period)`。两者都必须大于零。紧跟恰好 `length` 条记录，每条由两个小端 binary64 `(weight, value)` 构成，权重必须严格大于零，两个字段都必须有限。行号从零开始，文件顺序即时间顺序。读取普通文件，拒绝截断、尾随字节和无效的记录。

`gen` 生成由 `seed` 决定的带权周期信号。默认 `offset=0`、`scale=1`、`weight-scale=1`、`trend=0`。`trend` 表示整个首尾区间的线性变化量，在乘 `scale` 之前加到信号上。可用 `scale=0` 生成常量信号。种子为无符号 64 位整数。成功输出 `ok, rows, period, path`。

## Audit 接口

任务可直接作为顶层 JSON 对象，也可写成 `{"name":"example","tasks":[...]}`。批量输出包含 `name, ok, tasks`，保留任务顺序。任务的相对路径以规范文件所在目录为基准。成功项共有 `op, ok, rows`，并包含以下各项字段。

- `{"op":"acf","path":"series.bin","max_lag":64,"shards":8}` 输出 `max_lag, shards, acf, autocov`。两数组按滞后从 0 到 `max_lag` 排列。支持 0 到 256。
- `{"op":"ewma","path":"series.bin","alpha":0.05,"shards":8}` 输出 `alpha, shards, mean, variance, stddev`，均值、方差和标准差均对应最后一条记录。要求 `0 < alpha < 1`。
- `{"op":"season","path":"series.bin","period":24}` 输出 `period, season_r2`。可对同一文件提交不同的候选周期。使用任务给出的正整数周期。

ACF 与 EWMA 的 `shards` 为正整数，默认 1，超过行数时裁剪。输出报告裁剪后的值。分片是逻辑调度粒度，执行器可按机器资源限制并发工作线程数。

失败任务只输出 `op, ok=false, error_code`。错误码包括 `ERR_OP`（未知任务）、`ERR_ARGUMENT`（参数类型或数值无效）、`ERR_LAG_CAP`（滞后超限）、`ERR_IO`（文件访问失败）、`ERR_FORMAT`（文件格式或记录无效）、`ERR_RANGE`（数值超出支持的浮点范围）、`ERR_MEMORY`（无法分配工作区）。失败任务不影响同批其余任务。全部任务成功时退出 0，有失败时退出 1，规范文件或命令语法错误时退出 2，共享库无法加载时退出 3。输出为严格 JSON。

## 统计口径

令 `N` 为行数，`W = Σ_t w[t]`，`μ = Σ_t w[t] x[t] / W`，`t` 从 0 计。

### 加权自协方差和自相关

对每个滞后 `k`，使用同一个全序列均值。有效样本对为 `(t, t+k)`，其中 `0 ≤ t < N-k`。定义

```text
D   = Σ_t w[t] (x[t] - μ)^2
Q_k = Σ_{t=0}^{N-1-k} sqrt(w[t] w[t+k]) (x[t] - μ) (x[t+k] - μ)
autocov[k] = Q_k / W
acf[k]     = Q_k / D
```

当 `D > 0` 时 `acf[0] = 1.0`。常量序列的两个数组均为全零，包括第零项。滞后不小于行数时对应空和，该项两个值均为 0。

### 加权指数平滑

设 `q = 1-alpha`。第 0 条质量为 `w[0]`、均值为 `x[0]`、中心平方和为 0。每步将已有质量和中心平方和乘 `q`，再加入质量为 `alpha*w[t]`、取值为 `x[t]` 的观测。等价地，在末行 `n=N-1`，有效质量为

```text
b[0] = w[0] * q^n
b[t] = alpha * w[t] * q^(n-t)    (1 ≤ t ≤ n)
mean = Σ_t b[t] x[t] / Σ_t b[t]
variance = Σ_t b[t] (x[t] - mean)^2 / Σ_t b[t]
stddev = sqrt(variance)
```

等权时均值递推为 `m[t] = q*m[t-1] + alpha*x[t]`。方差取总体口径，单行或常量序列的方差与标准差为 0。

### 周期解释比例

按 `t % period` 对绝对行号分组。对每个非空相位 `j`，令 `W_j` 为相位权重和，`μ_j` 为其加权均值。定义 `season_r2 = Σ_j W_j (μ_j - μ)^2 / D`。常量序列和周期 1 返回 0。非恒定序列在周期不小于行数时返回 1。各候选周期的解释比例独立计算。

## 指标要求

- ACF 和周期解释比例对整体平移十亿、正比例换单位（包括 `1e-4`、`1e3`）与权重统一乘 `1e3` 或 `1e-3` 保持一致。
- EWMA 对整体平移十亿保持方差一致，换单位后标准差按比例绝对值缩放。整体权重换单位保持均值、方差和标准差一致。
- 对同一文件，ACF 与 EWMA 的统计字段在有效分片数变化时逐值相等。对照变换使用量级可区分的 binary64 样本，归一化统计值和换算回原单位的差异容许 `2e-10` 的绝对或相对舍入误差。大偏移均值允许两个输出末位单位的误差。写入时已舍入的观测值按实际编码值统计。
- 标准基准生成 30 万条观测，执行三项 ACF（滞后 64，分片 1、16、128）、两项 EWMA（分片 1、32）与一项周期检查。全部六项成功，`seconds` 不超过 0.70 秒，`rss_bytes` 不超过 48 MiB。`generation_seconds` 单独报告输入生成时间，`seconds` 覆盖整个审计批次，`rss_bytes` 为整个进程峰值驻留字节数。`tasks` 报告逐项耗时和摘要。
- `make asan` 在原生文件读取、边界滞后、超限分片和异常输入上零内存错误与未定义行为报告。
