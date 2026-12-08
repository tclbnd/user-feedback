# lregstat

带权多元回归审计工具。支持 1–16 个特征。构建和运行只需要 Python 3、支持 C11 的 Clang 或 GCC、POSIX 文件接口及 make。以下命令均在项目根目录运行。

```sh
make test
python3 -B lregstat.py gen metering.bin --rows 100 --features 3 --seed 51 --offset 1000000000
python3 -B lregstat.py audit metering.bin --alpha 0.2 --shard-rows 7 --include-rows
make bench
make asan
make clean
```

## Input

二进制文件使用小端序。24 字节头为 `<8sQQ`，依次为 `LRGST01\0`、行数、特征数。其后严格包含相应行数，每行为特征、响应、权重，全部为连续的 float64。文件头为零行、数据缺失或有额外字节时拒绝。行内数值应有限，权重可为零且至少有一行权重为正。文件在审计过程中应保持不变。

Python 接口 `audit(flat_rows, features, alpha=0.2, *, shard_rows=4096, units="standardized", rows=False)` 支持平铺数值序列和原生 `array('d')`。后者直接传递底层缓冲区，调用期间由调用方保持数据不变。数组无需文件头。`audit_file(path, alpha=0.2, *, shard_rows=4096, units="standardized", rows=False)` 接受上述文件。分片行数须为正整数，可设为 1 逐行合计。大分片允许在内部拆为较小批次。

## Output

`n`、`features`、`positive` 分别为总行数、特征数和正权重行数。截距 `intercept` 和 `coefficients` 用原始特征单位表示。在大基线下，逐行残差仍以内部拟合值为准。CLI 加 `--include-rows` 或 Python 传 `rows=True` 才会返回按原输入顺序排列的 `residuals`（响应减预测）和 `leverage`（自身影响量）。零权重的行有残差，自身影响为零，不影响全局汇总。缺失文件或非法数值等失败通过退出码 1 和带 `error` 的 JSON 报告。Python API 抛出 `OSError` 或 `ValueError`。

### 统计定义

令 `w_i` 为原权重除以正权总和，`m` 为正权重行数。`alpha` 在闭区间 `[1e-8, 1e8]` 内。拟合目标为 `sum(w_i * e_i²) + alpha * sum(theta_j²)`，截距不惩罚。默认 `standardized` 中 `theta_j` 是按带权总体标准差换算后的系数，常数列的系数为零。该口径支持各列独立的非零仿射单位换算。使用 `--units isotropic` 时，惩罚应用于原单位系数，在欧氏正交变换下保持预测一致。

- `df` 是帽矩阵迹，计入截距。
- `mse` 为 `sum(w_i * e_i²)`。
- `press` 为 `m * sum(w_i * (e_i/(1-h_i))²)`，其中 `h_i` 为逐行杠杆值。留一时固定全批确定的特征尺度和原权重的归一化分母，保留同一惩罚强度。带权留样误差按平均权重为 1 的单位汇总，整体换算可信度时保持不变。
- `gcv` 为 `mse / (1-df/m)²`。
- 仅一个正权重观测或相应分母在 8 个 float64 机器精度以内时，无法给出可靠留样量，相关字段返回 `null`。最终统计超出 float64 表示范围会报错。

## Benchmark

`make bench` 生成固定种子 51 的 500,000 行 × 8 特征数据，报告审计耗时 `seconds` 和进程峰值 `rss_bytes`。耗时从打开输入前开始，包含读入、验算和全部汇总，不含样本生成和输出打印。标准目标为 0.20 秒与 48 MiB。`make asan` 运行原生地址与未定义行为诊断。
