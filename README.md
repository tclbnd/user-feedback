# qiniuplift

活动投放前回放随机试投，用排序报告看不同覆盖量能多带来多少订单，也能把客群构成问题交给同事复查。使用 Python 3.9+ 标准库，将 UTF-8 JSON 文件传给命令。

    python3 -B qiniuplift_check.py fixtures/campaign.json

输出一行 JSON。退出 0 为成功，1 为文件或数据错误，2 为命令用法错误。库入口为 `qiniuplift.evaluate(doc)`。

## 输入

`score`、`treatment`、`outcome` 是等长数组，对应排序分、是否投放（整数 0/1）和可带符号的收益。两个试验组均要有样本。`score` 可接收 T-Learner 两个预测值之差，按高分优先。`covariates` 可选，键为属性名，值为与记录同序的有限数值列。`params.bins` 默认为 10，短表取记录数。`params.smd_threshold` 默认为 0.1，须为正数。

## 输出

`n, n_treatment, n_control` 是样本数量。`curve_points` 是曲线点数，`curve` 列出 `size, qini, uplift, random`，即覆盖人数及三条曲线对应的数值。曲线只在同分块的边界打点：同分用户无论导出表如何换行，截点规模和数值都不变，可直接用来圈定覆盖范围。截点 `size` 为当时实际可圈出的人数。

每个截点的 Qini 为 `累计处理组收益 - (n1/n0) × 累计对照组收益`，`n1/n0` 取该截点两组的实际规模，因此三比七等非均衡比例也能正确折算；`uplift` 是组内均值差。截点上暂时缺任一组时 `qini`、`uplift` 写 `null`，梯形积分跳过该段并连接两侧有限点，图表和表格其余部分照常输出。

`random` 是连接起点 `(0, 0)` 与最后一个截点 `(N, qini_final)` 的随机投放基准线。`qini_area, random_area` 是两条曲线按人数（梯形）积分的面积；`qini_coefficient = (qini_area - random_area) / (N × n_treatment)` 为扣除随机面积后按人群和投放规模归一的系数。`auuc` 是组内均值差 `uplift` 曲线按覆盖比例 `size/N` 积分的累计增益面积，与 Qini 面积相互独立，不会写进同一个字段。

`buckets` 按分数从高到低做等人数分桶（余数补在最前桶），各项含 `size, n_treatment, n_control, uplift, to_uplift`。`uplift` 是桶内实际组间均值差（缺一组时为 `null`）；`to_uplift` 是按全表投放比例 `p` 加权的 Transformed Outcome 均值（处理组权重 `1/p`，对照组权重 `-1/(1-p)`），缺组也能估计。`monotonic, violations` 与 `to_monotonic, to_violations` 各自报告降序分桶中越往后反而越高的桶位置，索引从零开始，`null` 桶跳过。`smd` 按属性名给出有符号标准化均值差（处理组减对照组，样本方差做池化），常量列无法标准化时为 `null`；`imbalanced` 列出绝对 SMD 超过 `smd_threshold` 的属性。无法估计的指标写 null。错误为 `{"error":{"code": "BAD_FIXTURE"}}` 等带代码的对象，另有 `BAD_RECORDS`、`BAD_PARAMS`、`BAD_COVARIATES`、`NUMERIC_ERROR`。
