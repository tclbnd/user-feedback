# absorbmc 渠道转化报告

运行 `python3 -B absorbmc_check.py fixtures/journeys.json`，或调用 `absorbmc.evaluate(doc)`。输入文件和输出报告都是 UTF-8 JSON。错误时命令退出 1，标准输出形如 `{"error":{"code":"BAD_INPUT"}}`，无法吸收的链用 `NON_ABSORBING`。

## Input

`states` 是 2 至 24 个互不相同的非空状态名。`success` 和 `drop` 是不同的终点，`start` 是起点，可直接指向任一终点。`channels` 列出要试算移除的状态，名称不得重复，也不包含起点或终点。最多 512 条 `edges`，格式为 `[来源, 去向, 次数]`，次数是 0 至 10^18 的整数。终点默认停在原地。输入可省去其自环，若有正计数的出边只能回到自身。所有名称都要在状态表内。

## Output

`transient` 和 `absorbing` 从 `states` 中按原顺序取相应名称。`transition` 按完整状态表排列行列。`fundamental` 是两轴均按活动状态排的访问次数矩阵。`steps` 与 `variance` 是逐活动状态的吸收时间统计，`absorption` 则逐活动状态给出到各终点的概率，终点列按 `absorbing` 顺序。`conversion` 是从起点出发的基准成交概率。`removals` 各项含 `channel`、`conversion`、`effect` 和 `share`，排列与 `channels` 相同。`effect` 是相对基线的成交损失。矩阵和统计数值采用约分后的分数文本，整数无分母。命令行内置测试用 `python3 -B -m unittest discover -s tests` 运行。
