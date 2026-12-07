# driftmon

`python3 driftmon_check.py [--json] <fixture.json>`
Python 3.9+ 标准库。UTF-8 JSON 输入，一行 JSON 输出。
退出码 0 成功，1 数据错，2 用法错。

## 流式监控

`algorithm` 为 `adwin` 或 `page_hinkley`，传非空 `samples`。
ADWIN 样本限 [0,1]。`delta` 默认 .002，限 (0,1)。
用 ADWIN 论文 §3.2 的 Hoeffding 界 `sqrt(ln(4n/delta)/(2m))`，m 取论文调和量。
ADWIN 返回 `length/mean` 及 `events`（`step/length/mean`），优先最短旧侧。
PH 的 `threshold/delta_mag/min_samples` 默认 50/.005/30。
`direction` 为 `increase`（默认）、`decrease` 或 `both`。
`reset_on_drift` 默认 true，重置告警方向。
PH 的 `events` 含 `step/direction/score`，上漂在先。
`step` 为全局 1 基步号。

## 分布审计

`psi` 输入 `baseline/current`、`edges` 或 `bins`（默认 10）。
切点严格递增，左闭右开，首尾箱向外延展。
取基线 7 型线性分位，合并重复切点。
零占比用 `epsilon`（默认 1e-6），平滑后保持原分母。
输出 `edges/baseline_counts/current_counts/contributions/value/band`。
`band` 为 `stable/moderate/significant`。
`csi` 在 `features` 中逐特征读写 PSI。

错误为 `{"error":{"code":"BAD_FIXTURE"}}`。
其余代码 `BAD_ALGORITHM/BAD_DELTA/OUT_OF_RANGE/NON_FINITE`、
`BAD_THRESHOLD/BAD_DELTA_MAG/BAD_MIN_SAMPLES/BAD_DIRECTION`、
`BAD_BINS/BAD_EPSILON/EMPTY_SAMPLE/NUMERIC_OVERFLOW`。
