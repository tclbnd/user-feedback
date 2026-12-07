# qiniuplift

活动投放前回放随机试投，用排序报告看不同覆盖量能多带来多少订单，也能把客群构成问题交给同事复查。使用 Python 3.9+ 标准库，将 UTF-8 JSON 文件传给命令。

    python3 -B qiniuplift_check.py fixtures/campaign.json

输出一行 JSON。退出 0 为成功，1 为文件或数据错误，2 为命令用法错误。库入口为 `qiniuplift.evaluate(doc)`。

## 输入

`score`、`treatment`、`outcome` 是等长数组，对应排序分、是否投放（整数 0/1）和可带符号的收益。两个试验组均要有样本。`score` 可接收 T-Learner 两个预测值之差，按高分优先。`covariates` 可选，键为属性名，值为与记录同序的有限数值列。`params.bins` 默认为 10，短表取记录数。`params.smd_threshold` 默认为 0.1。

## 输出

`n, n_treatment, n_control` 是样本数量。`curve_points` 是曲线点数，`curve` 列出 `size, qini, uplift, random`，即覆盖人数及三条曲线对应的数值。`qini_final, qini_area, random_area` 对应末点和按人数积分的两块面积。`qini_coefficient` 为扣随机线后按人群和投放规模归一的面积，`auuc` 按覆盖比例积分。

`buckets` 各项含 `size, n_treatment, n_control, uplift, to_uplift`，末两列分别是观察组间增益和 Transformed Outcome 均值。`monotonic, violations` 与 `to_monotonic, to_violations` 各自报告降序分桶的反升位置，索引从零开始。`smd` 按属性名给出有符号差异，`imbalanced` 列出超过阈值的属性。无法估计的指标写 null。错误为 `{"error":{"code": "BAD_FIXTURE"}}` 等带代码的对象。
