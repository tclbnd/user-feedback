# ddsketch

`python3 ddsketch_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库。读取 UTF-8 JSON，输出一行 JSON。
成功退出 0，夹具或业务错误 1，用法错误 2。

## 输入

根对象可提供以下字段。
`values` 是目标分片的采样数组，缺省为空。
`merges` 是依次并入的分片对象数组，缺省为空。
分片可提供 `values`，并覆盖下列配置，未覆盖时继承目标配置。
`alpha` 默认 0.01，须在开区间 (0,1) 内。
`zero_threshold` 默认 0，须非负，绝对值等于阈值也计作零桶。
`max_bins` 默认 128，限制每侧的非空桶数，须为正整数。
`collapse` 取 `collapse_lowest`（默认）或 `collapse_highest`。
`quantiles` 按要求的顺序给出 [0,1] 内的分位数，缺省为空。

## 输出

`count`、`min`、`max`、`sum` 按原始采样统计，浮点数按 binary64 输出。
`zero_count` 记录零桶权重，`pos_store`、`neg_store` 分别报告两侧桶。
每侧的 `bins` 为按索引升序排列的 [索引,计数]，`range` 为 [最小索引,最大索引]。
空 store 返回空数组和 null。空草图的 `min`、`max` 与各分位估计为 null。
`quantiles` 与请求逐项对应，秩为从零开始的 `floor(q * (count - 1))`。
估计依据 Masson 等人的 DDSketch（PVLDB 2019）。合并要求 `alpha` 与 `zero_threshold` 相同，采用目标容量和策略。

错误输出 `{"error":{"code":"BAD_FIXTURE"}}` 的结构。
配置码为 `INVALID_ALPHA`、`INVALID_THRESHOLD`、`INVALID_MAX_BINS`、`INVALID_COLLAPSE`。
样本或查询非法用 `INVALID_VALUE`、`INVALID_Q`，配置不兼容用 `INCOMPATIBLE_MERGE`。
采样、阈值及分位参数须为有限数值。输出无法以有限浮点数表示时用 `NUMERIC_OVERFLOW`。
