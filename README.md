# linucb

## CLI

`python3 linucb_check.py <fixture.json>`
`--json` 同义，文件为 UTF-8 JSON。

## Input

`mode` 为 disjoint 或 hybrid，`arms` 为非空唯一字符串列表。
`d` 为正整数，hybrid 另需正整数 `k`，disjoint 的 `k` 为 0 或省略。
`lambda` > 0，`alpha` ≥ 0，均有限。
`events` 按数组顺序回放，事件含非空 `decision_id`。
`type: "decide"` 给出非空且不重复的 `eligible_arms`。
`features` 按臂名映射到 `{"x":[…],"z":[…]}`。只读候选臂，向量需有限且维度分别为 d、k。k 为 0 时可省略 z。
`type: "feedback"` 给出有限实数 `reward`，布尔量不算数字。
`ttl` 可省略（永不过期）或给出非负整数。事件下标差 > ttl 时未兑现决策过期，ID 不可复用。

## Output

成功退出 0，输出 `steps`、`feedback_count`、`mean_reward`。
每步有 `decision_id` 与当步累计计数和均奖，决策步另有 `arm_id`、`scores`（臂名到分数）。
均奖无反馈时为 null。用未舍入分数选臂，同分按 arm_id 字典序升序，分数和均奖按 Python round 保留 8 位小数。

失败退出 1，输出 `{"error":{"code":…,"event":…}}`，事件下标从 0 开始，文件及配置错误用 null。
用法错误退出 2，由 argparse 输出。

## 错误码

`BAD_FIXTURE`、`BAD_CONFIG`、`BAD_EVENT`、`BAD_ARMS`、`BAD_FEATURE`、`BAD_DIMENSION`、`BAD_REWARD`。特征映射缺项或分量非法用 `BAD_FEATURE`，向量类型或长度错误用 `BAD_DIMENSION`。
`UNKNOWN_ID`、`DUPLICATE_ID`、`EXPIRED_ID`、`NUMERIC_ERROR`。

依据 [Li et al., WWW 2010 Algorithms 1–2](https://arxiv.org/abs/1003.0146)。
