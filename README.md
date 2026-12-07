# kvcacheh2o

## CLI

`python3 -B kvcacheh2o_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库，stdout 输出一份 JSON。
退出码 0 成功，1 输入非法，2 用法错误。

## Input

必填 `num_heads`、`num_kv_heads`、`sink_size`、`hh_size`、`recent_size`、`steps`；
可选 `decay`（(0,1]，默认 1）、`aggregate`（sum/mean，默认 sum）、
`rolling_positions`（默认 false）。`budget` 为三段预算之和。
`steps[t].attn` 有 `num_heads` 行，每行覆盖原位置 `0..t`，非负且和为 1（容差 1e-6）。
第 t 步依次为：追加 token t，计算该步注意力，再执行驱逐。

## Output

成功为 `{valid:true,error:null,steps,final,summary}`。
`steps[t]` 为 `{step,heads}`，`heads` 按 `kv_head` 升序，
每项 `{kv_head,retained,evicted,retained_mass,query_pos}`，位置均为原位置升序。
`retained_mass` 为组内各查询头原始行落在本步可见缓存上的质量均值。
`query_pos` 为查询的旋转位置，`rolling_positions` 为 true 时取其缓存内序号。
`final` 每项 `{kv_head,retained,scores}`，`scores` 与 `retained` 对齐。
`summary` 为 `{steps,budget,evicted_total,mean_retained_mass,min_retained_mass}`。
浮点输出 `round(x, 6)`；驱逐按（累计分数, pos）升序取最小者。

## Errors

失败为 `{valid:false,error:CODE}`，退出 1：INVALID_FIXTURE、INVALID_BUDGET、
HEAD_MISMATCH、ATTN_NOT_NORMALIZED、SEQ_OUT_OF_RANGE、INVALID_DECAY。

依据 Xiao 等 StreamingLLM（ICLR 2024）与 Zhang 等 H2O（NeurIPS 2023）。
