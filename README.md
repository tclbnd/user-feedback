# covrank

带权多维特征矩阵的流式统计审计工具（Python CLI + C11 计算核心，无第三方依赖）。

## 构建与命令
- `make`：编译共享库 `libcovcore.dylib`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译并运行原生诊断程序 `covcore_asan`
- `make test`：运行基础单元测试
- `make bench`：生成 250,000 行 x 12 列基准矩阵并运行多粒度协方差、秩相关与二次型距离压测

## 二进制矩阵格式（`CVMAT001`）
文件头为 8 字节魔数 `CVMAT001` 加两个小端 64 位有符号整数 `(rows, cols)`，后接 `rows` 条连续记录；每条记录包含 `cols + 1` 个小端双精度浮点数，依次为正样本权重 `w` 与 `cols` 个特征值 `x_0 .. x_{cols-1}`。

## CLI
1. `python3 -B covrank.py gen <out.bin> --rows N --cols D --seed S [--offset O] [--scale K] [--weight-scale WS] [--ties T]`
   生成确定性带权观测矩阵；当 `--ties T`（`T > 0`）时，第 0 与第 1 列会落入 `T` 个离散取值桶以模拟大量并列打分。输出一行 JSON。
2. `python3 -B covrank.py audit <spec.json>`
   按任务列表依次计算并输出 `{"name": S, "tasks": [...]}`，任务内相对路径以 `spec.json` 所在目录为基准：
   - `{"op": "cov", "path": F, "shards": K}`：`shards` 默认 1。返回 `ok, rows, cols, wsum, neff, mean, cov, corr, min_eig, max_eig`。可靠性权重协方差满足权重整体同乘正常数不变、特征常数平移不变、任意分片数一致（分片数超过行数时自动裁剪为有效分片）与对称半正定性；常量列相关系数对角为 0、非对角为 0。
   - `{"op": "rank", "path": F, "col_a": A, "col_b": B}`：返回 `ok, rows, col_a, col_b, spearman, ties_a, ties_b`，并列值按平均秩计入相关系数，满足样本行置换不变与严格单调递增变换不变；常量列返回有限值 `0.0`。
   - `{"op": "maha", "path": F, "queries": [[...]], "shards": K}`：返回 `ok, d2`（各查询点相对总体加权均值与无偏协方差的平方二次型距离），满足特征与查询同步平移及非零等比例缩放不变。
   若有任务失败（`ok=false`），进程退出码为 1，否则为 0。
3. `python3 -B covrank.py bench --rows 250000 --cols 12`
   运行标准多粒度压测并输出耗时（秒）、峰值驻留内存（字节）与关键摘要指标。

## 指标要求
- 全部统计不变量成立且支持高维宽表（含 `cols >= 32`）；
- `250000 x 12` 完整压测总耗时 `<= 0.80s`，峰值 RSS `<= 48 MiB`；
- `make asan` 零内存错误与未定义行为报告。
