# beamsearch — LLM 束搜索解码与多样性惩罚状态机

纯 Python 3.9+ 标准库实现的自回归 LLM Beam Search 解码引擎，支持长度惩罚、No-Repeat N-Gram 阻塞、最小长度约束、完结假设池与分组多样性束搜索（Diverse Beam Search）。

## CLI 契约

```bash
python3 -B beamsearch_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {
      "op": "decode",
      "config": {
        "vocab_size": 5,
        "bos_token_id": 0,
        "eos_token_id": 1,
        "num_beams": 2,
        "max_new_tokens": 4,
        "min_new_tokens": 0,
        "length_penalty": 1.0,
        "no_repeat_ngram_size": 0,
        "early_stopping": true,
        "num_return_sequences": 2,
        "num_beam_groups": 1,
        "diversity_penalty": 0.0
      },
      "prefix_logits": {"0": [0.0, -5.0, 2.0, 1.5, 0.5]},
      "default_logits": [0.0, 1.0, 0.5, 0.2, 0.1]
    }
  ]
}
```

- `vocab_size >= 2`、`bos_token_id`/`eos_token_id` 在 `[0, vocab_size-1]`；`num_beams >= 1`、`num_beam_groups >= 1` 且 `num_beams % num_beam_groups == 0`、`1 <= num_return_sequences <= num_beams`、`max_new_tokens >= 1`、`0 <= min_new_tokens <= max_new_tokens`、`no_repeat_ngram_size == 0` 或 `>= 2`（所有整数参数拒绝 `bool`）；`length_penalty >= 0`、`diversity_penalty >= 0`。
- `prefix_logits` 映射以逗号分隔的完整 token 序列（起始为 `str(bos_token_id)`）至长度为 `vocab_size` 的有限数值 logits 列表；未命中的前缀回退至 `default_logits`。

## 解码规范

- **数值稳定 Log-Softmax**：每步将当前前缀对应 logits 经数值稳定 `log_softmax` 转换为对数概率。
- **约束掩码**：
  - 当生成步数 `step < min_new_tokens`（1-based 新生成长度，含当前候选 token）时，屏蔽 `eos_token_id`（置 `-inf`）；
  - 当 `no_repeat_ngram_size = n >= 2` 时，基于当前完整序列（含 `bos_token_id`）历史已出现的 n-gram，屏蔽会导致重复 n-gram 的候选 token。
- **束展开与长度惩罚**：
  - 使用 Wu et al. 长度惩罚评分 $\text{score} = \frac{\sum \log p}{((5 + L) / 6)^\alpha}$，其中 $L$ 为新生成 token 数（不含 `bos_token_id`，含终止 `eos_token_id`）；
  - 每步单组束（组大小 $B_g = \text{num\_beams} / G$）生成所有合法候选并按得分降序（平局按完整序列字典序升序）排序：仅当 `eos_token_id` 候选排在**前 $B_g$ 名内**时写入该组完结池（保留最高分前 $B_g$ 条），同时顺次选取前 $B_g$ 个非 EOS 候选作为下一轮活跃束；
  - 分组多样性搜索（`num_beam_groups > 1`）：按组号 `0 .. G-1` 顺序扩展，第 `g` 组候选得分减去 `diversity_penalty * count`，其中 `count` 为 `0 .. g-1` 组在本步新选出的所有活跃/完结候选末位 token 与该候选 token 相同的次数；
  - 当 `early_stopping: true` 且所有分组的完结池均已收满 $B_g$ 条时，在该步结束后立即停止；否则执行满 `max_new_tokens` 步。
- **最终输出**：汇集所有分组的完结假设（若某组完结假设不足或 `early_stopping: false`，将其活跃束以当前长度惩罚分一并纳入候选），去重后按 `(-score, tokens)` 返回前 `num_return_sequences` 条。

## 输出契约

每个操作返回：
```json
{
  "op": "decode",
  "steps_executed": 3,
  "early_stopped": true,
  "sequences": [
    {"tokens": [0, 2, 3, 1], "finished": true, "raw_log_prob": -1.234567, "score": -1.234567}
  ]
}
```
`raw_log_prob` 与 `score` 保留 `6` 位小数（`round(x, 6)`）。
