# driftguard — 零依赖流式多维指标统计聚合、分片归并与分布漂移监控引擎

## 概览

`driftguard` 是纯 Python 3 标准库（零第三方依赖）实现的流式指标聚合、事件时间滑动窗口过滤、可控精度分位数草图合并与两样本分布漂移检测工具。

## 运行命令

```bash
python3 -B bin/driftguard.py analyze <events.jsonl>
python3 -B bin/driftguard.py merge <shard1.jsonl> <shard2.jsonl> [...]
python3 -B bin/driftguard.py bench
python3 -B -m unittest discover -s tests
```

## 输入协议（`<events.jsonl>`）

每行一条单行 JSON 记录（忽略空行），首条记录必须为配置头：

```json
{"op":"config","window_ms":60000,"allowed_lateness_ms":5000,"drift_alpha":0.05}
```

后续每条记录为一条指标事件（允许事件时间 `ts` 乱序到达）：
- `{"op":"obs","stream":"baseline"|"current","ts":10000,"value":12.5}`
  - `stream` 默认 `"current"`；`"baseline"` 记录用于构造对照基线分布，`"current"` 记录进入事件时间滑动窗口并参与最新窗口统计与漂移比较；
  - 对于 `"current"` 流：维护已观测最大事件时间戳 `max_ts`；当一条新事件 `ts` 到达时：
    - 若 `ts < max_ts - allowed_lateness_ms`（超期迟到事件）或最终落出活跃窗口 `[max_ts - window_ms, max_ts]` 之外，不得计入活跃窗口统计；超期迟到事件须计入 `dropped_late` 计数；
    - 窗口最终仅包含所有未被丢弃且满足 `max_ts - window_ms <= ts <= max_ts` 的 `"current"` 事件（支持乱序到达的合法窗口内事件）。

## 统计量与不变量协议

1. **高精度均值与样本无偏方差（Bessel 校正）**：
   - 对数量 $n \ge 2$ 的样本集 $\{x_i\}$，均值 $\bar{x} = \frac{1}{n}\sum x_i$，无偏样本方差 $s^2 = \frac{1}{n-1}\sum (x_i - \bar{x})^2$（$n < 2$ 时记 `0.0`）；
   - 必须在大基线偏移数据（如 `1e9 + N(0, 1)`）下保持数值稳定，严禁因灾难性相消产生负方差或有效精度丢失；
   - `merge` 子命令对多个独立分片聚合出的中间摘要执行归并时，归并后的全局 `count`、`mean`、`variance`、`min`、`max` 必须与全量单流计算结果严格一致（浮点误差 `<= 1e-8`）。
2. **高精度可归并分位数（`p50`, `p95`, `p99`）**：
   - `analyze` 与 `merge` 输出的 `min <= p50 <= p95 <= p99 <= max` 必须严格单调；
   - 在任意偏斜或双峰分布的多分片合并场景下，估计分位数在全局有序样本中的真实排名偏差须满足 `|rank(est) / N - q| <= 0.015`。
3. **两样本分布漂移检测（KS 检验）**：
   - 当 `baseline` 与活跃 `current` 窗口均有至少 `20` 个样本时，计算两样本 Kolmogorov–Smirnov 统计量 $D = \sup_x |F_{\text{base}}(x) - F_{\text{cur}}(x)| \in [0, 1]$，按渐近临界值 $c(\alpha)\sqrt{\frac{n_1 + n_2}{n_1 n_2}}$（$\alpha = 0.05$ 取 $c = 1.358$，$\alpha = 0.01$ 取 $c = 1.628$，通用 $c(\alpha) = \sqrt{-\frac{1}{2}\ln(\alpha/2)}$）判定 `drift = (D > critical)`；样本不足 20 时 `drift = false`、`ks_stat = 0.0`；严禁出现除零错误。

## 命令输出与错误处理

1. `python3 -B bin/driftguard.py analyze <events.jsonl>`：
   - 退出码 `0` 输出单行 JSON：
     `{"ok":true,"active_count":N,"dropped_late":DL,"expired":EX,"mean":M,"variance":V,"min":MN,"p50":P50,"p95":P95,"p99":P99,"max":MX,"ks_stat":D,"drift":false,"checksum":"<16位小写hex>"}`
2. `python3 -B bin/driftguard.py merge <shard1.jsonl> <shard2.jsonl> [...]`（至少 2 个分片文件）：
   - 对各分片独立汇总并合并其摘要，退出码 `0` 输出单行 JSON：
     `{"ok":true,"shards":S,"count":N,"mean":M,"variance":V,"min":MN,"p50":P50,"p95":P95,"p99":P99,"max":MX,"checksum":"<16位小写hex>"}`
3. 非法输入（文件缺失、非法 JSON、缺少配置头、非有限值 `NaN`/`Inf`、负窗口或负迟到参数、非法 `drift_alpha`、多余或缺失参数）退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。
4. `python3 -B bin/driftguard.py bench`：
   - 生成 `100000` 条含大基线偏移（`1e9`）、重尾偏斜双分片、乱序与超期事件以及对照/漂移两阶段流的综合压测，核验全部统计不变量（无负方差、归并精确对齐、分位数单调与排名误差 `<= 0.015`、漂移准确检测且平稳零误报），退出码 `0` 输出单行 JSON：
     `{"ok":true,"events":100000,"invariants_passed":6,"max_quantile_rank_err":E,"checksum":"<16位小写hex>","seconds":S,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`events == 100000`、`invariants_passed == 6`、`max_quantile_rank_err <= 0.015`、`seconds <= 0.45`、峰值 RSS `<= 64 MiB`。
