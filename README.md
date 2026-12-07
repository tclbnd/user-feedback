# conformal

Python 3.9+，仅标准库。

## CLI

`python3 -B conformal_check.py <fixture.json> [--json]`
两种调用均输出 JSON，退出码 0 成功、1 输入错误、2 用法错误。

## Input

必填 `mode`、`alpha`、`calibration`、`test`。
模式 `split` / `cqr` / `aps`，以及 `mondrian` / `weighted`。
后两者的 `base` 可选前三者，默认 `split`。
样本 `pred` 对应点值、分位数对或定长概率数组，概率精确和为 1。
真实值 `y` 在测试侧可省。APS 标签为从零起的整数索引。
`group` 为非空字符串，Mondrian 必填。加权模式的校准行给 `weight`，测试行给 `w_test`。
APS 的 `randomized` / `allow_empty` 默认 false，随机模式逐行给 `u`（0 到 1）。

## Output

`threshold` 为单值、含未见群组的阈值表或逐测试点数组。正无穷写作 `"Infinity"`。
`predictions` 按测试顺序，闭区间或类别数组。空区间为 []，宽度为 0。
无界下端为 `"-Infinity"`。类别按概率降序、索引升序，确定式含抵达或跨阈值的首类，随机式用闭边界。
`empirical_coverage`、`group_coverage` 仅计有标签行，空分母为 null。
`avg_interval_width` 或 `avg_set_size` 计全部测试行，空批为 null，无界均宽为 `"Infinity"`。
只在输出时舍入到 6 位小数，中点取偶。成功 `error=null`，失败只含 `error`。

错误码 `INVALID_FIXTURE` / `INVALID_MODE` / `INVALID_ALPHA` / `EMPTY_CALIBRATION`
`INVALID_PREDICTION` / `INVALID_PROBABILITIES` / `INVALID_LABEL` / `INVALID_GROUP` / `INVALID_U` / `INVALID_WEIGHT`

依据 Vovk 等（2005），Romano 等（CQR 2019、APS 2020），Tibshirani 等（2019）。
