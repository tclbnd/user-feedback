# loraserve

`python3 loraserve_check.py [--json] <fixture.json>`
UTF-8 JSON 输入输出。成功 0，数据错误 1，用法错误 2。

## Input

`config` 含正整数 `total_pages,page_size,unit_weight,tokens_per_page,
max_batch_tokens,max_active_adapters,aging?,max_ticks?`，末两项默认 4、1000。
`adapters` 为 ID 到正整数 rank，`unit_weight` 含全部层。
`requests` 为 `{id,adapter,arrival,prompt_tokens,max_new_tokens,priority?}`。
到达从 0 开始，令牌数为正整数，priority 默认 0。

权重页为 ceil(rank×unit_weight/page_size)，KV 页为 ceil(序列长度/tokens_per_page)。
解码每条计 1 token，首次准入计提示长度，续跑计 1。
普通队列按 priority 降序、未缓存权重页、arrival、ID 升序，缓存为 0。
达 aging 优先，按 arrival、ID 升序；其队首受阻时停止准入。
抢占按 priority 升序、最近准入优先；LRU 同 tick 按 ID 升序。

## Output

`ticks` 含 `tick,admitted,decoded,completed,rejected,evicted,preempted`；
`ranks` 为解码数按秩分桶，`resident,pinned` 按 ID 升序；
`pages` 含 `used,kv,adapters,utilization`，利用率为 0–1。
`requests` 为 ID 到 `{status,generated,reason?}`，拒绝原因为 capacity/batch。
`metrics` 含 `avg_queue_delay,cache_hit_rate,evictions,preemptions`。
延迟计首次准入，命中率计全部准入，空分母为 0。

`error.code` 为 `BAD_FIXTURE / BAD_CONFIG / BAD_REQUEST /
UNKNOWN_ADAPTER / TICK_LIMIT`，超限保留部分结果。

依据 [Sheng et al., S-LoRA (MLSys 2024)](https://arxiv.org/abs/2311.03285)。
