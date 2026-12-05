# specdecode — LLM 投机解码残差验证与动态草稿窗口状态机

纯 Python 3.9+ 标准库实现的 Speculative Decoding 验证接受采样引擎，遵循 Leviathan et al. 2023（Fast Inference from Transformers via Speculative Decoding）与 Chen et al. 2023（Speculative Sampling）的修正拒绝采样算法，并统计 KV Cache 回滚与自适应草稿步长。

## CLI 契约

```bash
python3 -B specdecode_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每份输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法、矩阵维度不匹配或文件不可读时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项为 `{"op": "simulate", "config": {...}, "steps": [...]}`：
- `config`: `{"vocab_size": int, "temperature": float, "top_k": int|None, "top_p": float|None, "eos_token_id": int|None, "max_new_tokens": int, "init_k": int, "min_k": int, "max_k": int, "grow_step": int, "shrink_step": int, "low_threshold": float, "ema_alpha": float}`。
- 约束：整数项为正严格整数且 `min_k <= init_k <= max_k`；`temperature` 非负有限；`top_p` 在 `(0, 1]`；`eos_token_id` 为合法词表索引或 `null`；`low_threshold`、`ema_alpha` 在 `[0, 1]`。
- `steps[i]`: `{"draft_tokens": [int], "draft_logits": [[float]], "target_logits": [[float]], "u_accept": [float], "u_sample": float}`，其中 `K = len(draft_tokens) >= 1`，`draft_logits` 与 `u_accept` 长度为 `K`，`target_logits` 长度为 `K + 1`，每行 logits 长度为 `vocab_size`，随机数均在 `[0, 1)`。

## 解码规范

- **分布**：`temperature == 0` 为贪心模式（argmax 平局取最小 token id）；否则对 logits 做温度缩放与稳定 Softmax，再按 `top_k`、`top_p` 截断并重归一化，草稿与目标分布分别处理，平局按 token id 升序。
- **验证**：随机模式按论文以 `min(1, p(x)/q(x))` 判定接受（`u_accept[i]` 小于接受率即接受），拒绝时从残差分布 `norm(max(0, p - q))` 采样修正 token；全部接受时从 `target_logits[K]` 采样 bonus token。采样一律按 `u_sample` 做逆 CDF（取首个累计概率大于 `u_sample` 的 token）。
- **停机**：输出 `eos_token_id` 或达到 `max_new_tokens` 后会话结束，剩余步骤不再执行；`stopped_reason` 取 `EOS`、`MAX_TOKENS` 或 `STEPS_EXHAUSTED`。
- **KV 回滚**：`kv_rollback` 为本步提交的 `K` 个草稿槽位中未被保留的数量。
- **草稿窗口**：`step_acceptance_rate` 为本步被接受草稿数除以实际验证的草稿数；EMA 首步取该值，之后按 `ema_alpha` 平滑。本步草稿全部接受时 `next_k` 增加 `grow_step`（不超过 `max_k`），接受率低于 `low_threshold` 时减少 `shrink_step`（不低于 `min_k`），否则不变。

## 输出契约

- `simulate`: `{"op": "simulate", "stopped_reason": str, "emitted_tokens": [int], "total_emitted": int, "total_drafted": int, "total_accepted_draft": int, "total_kv_rollback": int, "final_k": int, "final_ema_acceptance": float, "mean_tokens_per_step": float, "steps": [...]}`
- `steps[i]`: `{"step": int, "effective_k": int, "accepted_draft": int, "emitted": [int], "bonus_emitted": bool, "kv_rollback": int, "hit_eos": bool, "step_acceptance_rate": float, "next_k": int}`
- 所有浮点指标统一 `round(x, 6)`。
