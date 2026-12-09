# pcastat

大规模带权主成分方差谱与重构误差审计工具。支持 1 至 16 个连续特征。构建与运行只需要 Python 3、支持 C11 的 Clang 或 GCC、POSIX 文件接口及 make。以下命令均在项目根目录运行。

```sh
make test
python3 -B pcastat.py gen sensor.bin --rows 120 --features 6 --seed 57 --offset 1000000000
python3 -B pcastat.py audit sensor.bin --k 2
make bench
make asan
make clean
```

## Input

二进制文件使用小端序。24 字节文件头为 `<8sQQ`，依次为 `PCAST01\0`、行数 `n`、特征数 `p`（`1 <= p <= 16`）。其后严格包含 `n` 行，每行 `p + 1` 个连续 float64，依次为 `x_0, ..., x_{p-1}, weight`。文件头 `n == 0`、`p` 越界、魔数错误、数据截断或有尾随多余字节时拒绝。

Python 接口：
- `audit(flat_rows, features, *, k=2, shard_rows=4096)`：接受平铺数值序列或原生 `array('d')`（无需文件头），长度须为 `features + 1` 的正整数倍。
- `audit_file(path, *, k=2, shard_rows=4096)`：读取上述二进制文件。

输入合法性规则：
- `1 <= features <= 16`，`1 <= k <= features`，`shard_rows >= 1` 须为整数；
- 所有特征值与权重须为有限浮点数，权重须满足 `weight >= 0`；
- 权重为 `0` 的记录被彻底忽略，不计入 `positive`，不影响均值与方差谱（但其自身数值仍须有限）；
- 至少存在一条 `weight > 0` 的记录，否则拒绝。

非法输入或读取失败时，CLI 退出码为 `1` 并输出带 `error` 字段的 JSON；Python API 抛出 `ValueError` 或 `OSError`。

## Output

成功时输出 JSON 对象（Python API 返回对应字典）：

- `ok`: `true`
- `n`: 总行数
- `features`: 特征维数 `p`
- `k`: 保留主成分数
- `positive`: 正权重行数
- `total_variance`: 带权总体协方差矩阵的迹 `tr(Sigma) = sum_{j=1}^p lambda_j`，其中
  `Sigma_{ab} = sum_{w_i > 0} (w_i / W) * (x_{ia} - mu_a) * (x_{ib} - mu_b)`，`W = sum w_i`，`mu_a = sum (w_i / W) * x_{ia}`。
- `eigenvalues`: 长度为 `p` 的列表，按降序排列的对称协方差矩阵非负特征值 `[lambda_1, ..., lambda_p]`。
- `explained_ratio`: 长度为 `p` 的列表，各项为 `lambda_j / total_variance`；当 `total_variance == 0` 时为全 `0.0` 列表。
- `cumulative_k`: 前 `k` 个主成分累计方差解释比 `sum_{j=1}^k lambda_j / total_variance`；当 `total_variance == 0` 时返回 `0.0`。
- `reconstruction_mse`: 保留前 `k` 个主成分后的带权均方重构误差 `sum_{j=k+1}^p lambda_j`（与 `total_variance - sum_{j=1}^k lambda_j` 严格一致；当 `k == p` 时为 `0.0`）。
- `effective_rank`: 参与比有效维度 `(sum_j lambda_j)^2 / sum_j (lambda_j^2)`；当 `total_variance == 0` 时返回 `0.0`。
- `spectral_entropy`: 特征谱香农熵 `-sum_{lambda_j > 0} p_j * ln(p_j)`，其中 `p_j = lambda_j / total_variance`；当 `total_variance == 0` 时返回 `0.0`。
- `condition_number`: 协方差矩阵条件数 `lambda_1 / lambda_p`；当 `total_variance == 0` 或 `lambda_p <= 1e-12 * lambda_1`（秩亏奇异，含完全共线列、常数列或单正权样本）时返回 `null`。

若带量纲输出字段（`total_variance`、`eigenvalues`、`reconstruction_mse`）超出 float64 有限范围则报错。各特征独立平移、欧氏正交旋转、权重整体正倍率缩放、行序打乱与任意分片下，特征谱严格一致；全体特征同乘非零标量时，无量纲量（`explained_ratio`、`cumulative_k`、`effective_rank`、`spectral_entropy`、`condition_number`）严格不变。

## Benchmark

`make bench` 生成固定种子 `57` 的 500,000 行 × 8 特征数据（默认 `k=3`），报告审计耗时 `seconds` 与进程峰值 `rss_bytes`。耗时从打开输入前开始，包含读入、校验与全部计算，不含数据生成与结果打印。标准目标：`seconds <= 0.18`，峰值驻留内存 `<= 48 MiB`。`make asan` 运行原生地址与未定义行为诊断。
