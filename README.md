# driftstat

面向大规模加权一维观测流的两样本分布漂移统计审计工具（Python CLI + C11 核心，无第三方依赖）。

## 构建与命令
- `make`：编译共享库 `libdriftcore.dylib`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译并运行原生诊断程序 `driftcore_asan`
- `make test`：运行基础单元测试
- `make bench`：生成 400,000 + 400,000 双流并运行全套漂移审计基准

## 二进制流格式（`DFSM0001`）
文件头为 8 字节魔数 `DFSM0001` 与小端 64 位有符号行数 `rows`，后接 `rows` 条记录，每条记录为两个小端双精度浮点数 `(weight, value)`（权重须为正有限值）。

## CLI
1. `python3 -B driftstat.py gen <out.bin> --rows N --seed S [--offset O] [--scale K] [--weight-scale WS] [--ties T] [--shape normal|heavy|bimodal]`
   生成确定性加权流，输出一行 JSON。
2. `python3 -B driftstat.py audit <spec.json>`
   顺序执行任务并输出 `{"name": S, "tasks": [...]}`，相对路径以 `spec.json` 所在目录为准：
   - `{"op": "compare", "ref": P, "cur": Q, "bins": B}`（`bins` 默认 10，支持 `2..256`）：
     返回 `ok, ref_rows, cur_rows, ks, w1, psi, ref_q25, ref_q50, ref_q75, ref_iqr, cur_q50, cur_iqr`。
     - **加权两样本 KS**：`sup_x |F_P(x) - F_Q(x)|`，对重复取值按右连续累积分布合并所有相等值后再取差；满足对称性、严格单调递增变换不变与权重整体缩放不变。
     - **加权一维 Wasserstein-1**：`∫ |F_P(x) - F_Q(x)| dx`，精确积分；满足非负对称、常数平移不变、线性缩放齐次（`W1(sP, sQ) = |s| W1(P, Q)`）与权重缩放不变。
     - **加权分位数**：按升序 `(x_0 <= ... <= x_{n-1})` 与归一化正权重累积中点位置 `c_i = (sum_{k<i} w_k + 0.5*w_i) / W` 做分段线性插值（端点外钳位到 `x_0`/`x_{n-1}`），`iqr = q75 - q25`。
     - **加权等频分箱 PSI**：以参考流 `P` 的 `B-1` 个内部下分位点 `e_k = inf{x : F_P(x) >= k/B}`（`k = 1..B-1`，按右连续加权经验分布定义，第 `0` 箱 `x < e_1`、中间箱 `e_k <= x < e_{k+1}`、末箱 `x >= e_{B-1}`；若相邻边界重合则对应空区间权重占比为 0）统计归一化权重占比 `p_k, q_k`，采用归一化平滑 `p'_k = (p_k + 1e-6)/(1 + B*1e-6)` 计算 `sum((p'_k - q'_k) * ln(p'_k / q'_k))`；满足非负、自比归零、权重整体缩放不变与严格单调递增变换不变。
   若有任务失败（`ok=false`），退出码为 1，否则 0。
3. `python3 -B driftstat.py bench --rows 400000`
   对 400,000 + 400,000 双流运行多箱数（`bins=10, 64`）与反向对称对比压测并报告耗时与峰值 RSS。

## 指标要求
- 全部统计不变量成立且支持大箱数（含 `bins >= 64`）；
- `400000 + 400000` 完整审计耗时 `<= 0.50s`、峰值驻留内存 `<= 40 MiB`；
- `make asan` 零内存错误与未定义行为报告。
