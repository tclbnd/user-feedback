# tdigest

流式带权极端尾部近似分位数草图引擎（Merging t-Digest，C++17）。

## 数学契约与核心不变量

- 每个草图实例由压缩参数 `delta >= 20`（默认 `100`）配置，维护有序质心集合 `(mean_i, weight_i)` 与精确全局极值 `min_val`、`max_val`。
- 内部质量为无量纲比值：每个质心权以实例的单位权 `wscale_` 归一化存储，压缩后总质量重新归一到质心个数，故内部数值始终远离上溢/下溢。
- 尺度函数采用混合尺度：`k(q) = scale/2 * (A*asin(2q-1)/(pi/2) + B*log(q/(1-q))/L) / (A+B)`（`A=2, B=1, L=log((1-eps)/eps)`，`eps=1e-6`）。arcsin 项在体中提供均匀分辨率、在两端给出平方根型加密；log-odds 项在 `q→0`、`q→1` 处给出乘积（几何）型加密，因此极低尾与极高尾同时获得大量窄簇。总 k 值域固定为 `[−scale/2, scale/2]`。
- 合并压缩采用贪心扫描并保证除单观测质心外每簇满足 `k(q_right) - k(q_left) <= 1.0`，且奇偶交替方向扫描消除多轮合并偏置；由此 `centroids <= ceil(delta) + 4` 恒成立。
- 正权重缩放不变性：任意带正权重观测 `(x, w)`（`w > 0`，允许跨 `1e-180..1e180` 量级）若全部权重乘以同一正常数 `c`，输出的分位数、CDF、极值与质心结构须保持不变，绝不可因权重乘加产生 `NaN`/`Inf` 或下溢归零。实现通过对各实例单位权做比例换算达成该不变量。
- 严格不变量：
  - `quantile(0.0) == min_val`，`quantile(1.0) == max_val`；
  - 对任意 `0 <= q1 < q2 <= 1`，`min_val <= quantile(q1) <= quantile(q2) <= max_val`；
  - `cdf(x)` 对 `x < min_val` 为 `0.0`，`x >= max_val` 为 `1.0`，全实数轴单调不减；
  - 合并后极值与计数精确保留（含远远小于/大于主体权重的分片），与归并次序无关；
  - 压缩后质心数严格受控（`centroids <= ceil(delta) + 4`）。

## 命令入口与脚本协议

```bash
make all
make test
make asan
./tdigest run <ops.txt>
./tdigest bench
```

`ops.txt` 支持的指令（每行一条，忽略空行与 `#` 注释）：
- `NEW <name> <delta>`：新建草图实例
- `ADD <name> <x> [w]`：写入观测（默认权重 `1.0`；非法非有限数或 `w <= 0` 忽略并计入 `invalid_inputs`）
- `MERGE <dst> <src>`：将 `src` 无偏归并入 `dst`（不破坏 `src`）
- `QUANTILE <name> <q>`：查询分位点 `q in [0, 1]`
- `CDF <name> <x>`：查询经验累积分布值
- `STATS <name>`：输出当前实例摘要（`count`、`total_weight`、`centroids`、`min`、`max`、`invalid_inputs`、`digest`）

## 输出格式与性能目标

- `./tdigest run <ops.txt>`：对每条 `QUANTILE`、`CDF`、`STATS` 输出单行 JSON。
- `./tdigest bench`：4 分片合计 1,200,000 条重尾混合分布带权观测与分层归并（`delta = 200`），要求 `ok == true`、`err_p50 <= 0.005`、`err_p99 <= 0.001`、`err_p999 <= 0.0003`、`err_p9999 <= 0.0001`、`monotonic_violations == 0`、`centroids <= 220`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`。
