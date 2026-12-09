# kdestat

大规模带权一维高斯核密度估计、稳健自适应带宽与微分熵审计工具。支持 8 至 256 个等距密度网格节点。构建与运行只需要 Python 3、支持 C11 的 Clang 或 GCC、POSIX 文件接口及 make。以下命令均在项目根目录运行。

```sh
make test
python3 -B kdestat.py gen wind.bin --rows 200 --seed 58 --offset 1000000000
python3 -B kdestat.py audit wind.bin --grid-size 64 --bw-scale 1.0
make bench
make asan
make clean
```

## Input

二进制文件使用小端序。24 字节文件头为 `<8sQQ`，依次为 `KDEST01\0`、记录数 `n`、保留字段（固定为 `0`）。其后严格包含 `n` 条记录，每条 16 字节，按 `<dd` 存放 `(value, weight)` 两个 float64。文件头 `n == 0`、魔数错误、保留字段非零、数据截断或有尾随多余字节时拒绝。

Python 接口：
- `audit(flat_rows, *, grid_size=64, bw_scale=1.0, shard_rows=4096)`：接受按 2 个一组的平铺数值序列或原生 `array('d')`（无需文件头），长度须为正偶数。
- `audit_file(path, *, grid_size=64, bw_scale=1.0, shard_rows=4096)`：读取上述二进制文件。

输入合法性规则：
- `grid_size` 须为 `[8, 256]` 内的整数；
- `bw_scale` 须为 `[0.1, 10.0]` 内的有限正数；
- `shard_rows` 须为正整数；
- 所有 `value` 须为有限浮点数，`weight` 须为有限非负数（`weight >= 0`）；
- 权重为 `0` 的记录彻底忽略，不计入 `positive`，不影响任何统计结果（但其自身数值仍须有限）；
- 至少存在一条 `weight > 0` 的记录，否则拒绝。

非法输入或读取失败时，CLI 退出码为 `1` 并输出带 `error` 字段的 JSON；Python API 抛出 `ValueError` 或 `OSError`。

## Output

成功时输出 JSON 对象（Python API 返回对应字典）：

- `ok`: `true`
- `n`: 总记录条数
- `positive`: 正权重记录条数
- `n_eff`: 总体 Kish 有效样本量 `W^2 / sum(w_i^2)`，其中 `W = sum(w_i)`
- `mean`: 带权均值 `mu = sum (w_i / W) * x_i`
- `std`: 带权总体标准差 `sigma = sqrt(sum (w_i / W) * (x_i - mu)^2)`
- `iqr`: 带权四分位距 `Q(0.75) - Q(0.25)`。将正权记录按 `x` 升序合并相同取值后的唯一有序值记为 `(x_(1), W_(1)), ..., (x_(m), W_(m))`，各点对应归一化累计权重中点 `u_k = (C_{<k} + 0.5 * W_(k)) / W`；目标分位点 `p` 在相邻中点间线性插值，超出首尾中点时钳位至 `x_(1)` 或 `x_(m)`。
- `bandwidth`: 稳健自适应 Silverman 带宽 `h = bw_scale * 0.9 * s_rob * n_eff^(-1/5)`，其中当 `iqr > 0` 时 `s_rob = min(sigma, iqr / 1.349)`，否则 `s_rob = sigma`。当 `sigma == 0`（全常量或单正权样本）时 `h = 0.0`。
- 网格密度与梯形积分汇总：当 `sigma > 0` 时，在闭区间 `[a, b] = [mu - 4*sigma, mu + 4*sigma]` 上取 `M = grid_size` 个等距节点 `t_j = a + j * Delta`（`Delta = 8*sigma / (M - 1)`），计算精确带权高斯核密度：
  `f(t_j) = (1 / (W * h * sqrt(2*pi))) * sum_{w_i > 0} w_i * exp(-0.5 * ((t_j - x_i) / h)^2)`。
  使用复合梯形权 `c_0 = c_{M-1} = 0.5`，其余 `c_j = 1.0`：
  - `grid_mass`: 网格积分质量 `Delta * sum_j c_j * f(t_j)`（无量纲）
  - `roughness`: 无量纲粗糙度 `sigma * Delta * sum_j c_j * f(t_j)^2`
  - `differential_entropy`: 网格香农微分熵 `-Delta * sum_{f(t_j) > 0} c_j * f(t_j) * ln(f(t_j))`
  - `renyi2_entropy`: 二阶 Rényi 微分熵 `-ln(Delta * sum_j c_j * f(t_j)^2)`
  - `mode_z`: 网格最大密度节点 `t_{j*}` 的标准化位置 `(t_{j*} - mu) / sigma`（并列取最小索引）
  - `peak_scaled_density`: 峰值无量纲密度 `sigma * max_j f(t_j)`
- 退化保护：当 `sigma == 0` 时，输出 `std = 0.0`, `iqr = 0.0`, `bandwidth = 0.0`, `grid_mass = 0.0`, `roughness = 0.0`, `peak_scaled_density = 0.0`, `differential_entropy = null`, `renyi2_entropy = null`, `mode_z = null`。

若带量纲输出超出 float64 有限范围则报错。平移变换不改变 `std`/`iqr`/`bandwidth`/质量/粗糙度/微分熵/峰值；尺度缩放 `x -> s*x`（`s != 0`）使 `std`/`iqr`/`bandwidth` 乘 `|s|`，`differential_entropy` 精确增加 `grid_mass * ln(|s|)`，`renyi2_entropy` 精确增加 `ln(|s|)`，`grid_mass`/`roughness`/`peak_scaled_density` 保持不变；权重整体正倍率缩放不改变任何统计量。

## Benchmark

`make bench` 生成固定种子 `58` 的 500,000 条采样（64 节点密度网格），报告审计耗时 `seconds` 与进程峰值 `rss_bytes`。耗时从打开输入前开始，包含读入、校验与全部计算，不含数据生成与结果打印。标准目标：`seconds <= 0.16`，峰值驻留内存 `<= 48 MiB`。`make asan` 运行原生地址与未定义行为诊断。
