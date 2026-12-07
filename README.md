# dpocalib

`python3 -B dpocalib_check.py <input.json> [input.json ...]`

stdout 为与输入文件顺序一致的 JSON 报告数组。
退出码 `0` 表示全有效，`1` 表示有文件、JSON 或结构错误，`2` 表示无参数。

## Input

- 根对象为 `{name: string, operations: object[]}`，名称与操作数组非空。
- 每项的 `op` 为 `evaluate_batch`，`method` 为 `dpo|cdpo|ipo|simpo`。
- `beta` 为有限正数。`label_smoothing` 取 `[0, 0.5)`，默认 `0`，用于 `cdpo`、`simpo`。
- `gamma` 为有限非负数，默认 `0.5`，用于 `simpo`。
- `samples` 非空，`sample_id` 非空，每项为 `{sample_id: string, chosen: side, rejected: side}`。
- `side` 为 `{policy_logps: number[], mask: int[], ref_logps?: number[]|null}`。
- 对数概率须为有限数，`mask` 的 `1` 表示有效回答 token，`0` 表示忽略。
- `simpo` 不使用参考模型，采用回答长度归一化。

## Output

- 报告为 `{name: string, valid: bool, error: string|null, results: array}`。
- 结果含 `op`、`method`（字符串）、`ok: bool`、`error_code: null|"NO_VALID_SAMPLES"`、
  `valid_count: int` 与 `skipped_samples: {sample_id: string, reason: string}[]`。
- 批次统计有 `mean_loss`、`reward_accuracy`、`mean_chosen_reward`、
  `mean_rejected_reward`、`mean_margin`、`chosen_logp_delta`，均为 `number|null`，`reward_accuracy` 使用比例。
- `per_sample` 为对象数组，每项含 `sample_id: string` 及数值字段
  `chosen_reward`、`rejected_reward`、`margin`、`loss`。
- `reason` 枚举为 `LENGTH_MISMATCH`、`MISSING_REF_LOGPS`、`INVALID_MASK_EMPTY`、`POSITIVE_LOGP`。
- `diagnostics` 为去重升序数组，成员为 `REWARD_COLLAPSE`、
  `CHOSEN_LIKELIHOOD_DISPLACEMENT`、`LENGTH_BIAS_RISK`。
- 浮点结果舍入至六位小数。标准为 DPO、保守 DPO（cDPO）、Identity Preference Optimization（IPO）
  与 Simple Preference Optimization（SimPO）。
