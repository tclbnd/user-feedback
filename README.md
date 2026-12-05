# logitsamp — LLM 采样 Logits Processor 与 Mirostat v2 引擎

纯 Python 3.9+ 标准库实现的语言模型解码采样 Logits 处理流水线，遵循 Keskar 2019 (CTRL)、Holtzman 2020 (Nucleus Top-p)、Nguyen 2024 (Min-p) 与 Basu 2021 (Mirostat v2) 规范。

## CLI 契约

```bash
python3 -B logitsamp_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `process_logits`: `{"op": "process_logits", "logits": [float], "generated_ids": [int], "repetition_penalty": float, "frequency_penalty": float, "presence_penalty": float, "temperature": float, "top_k": int|None, "top_p": float|None, "min_p": float|None, "min_tokens_to_keep": int}`（除 `logits` 外均可选，默认惩罚关闭、`temperature=1.0`、`min_tokens_to_keep=1`）。
- `mirostat_v2`: `{"op": "mirostat_v2", "logits": [float], "tau": float, "eta": float, "mu": float|None, "chosen_token_id": int|None}`（`mu` 省略时默认 `2*tau`）。

## 采样规范

- **顺序流水线**：`process_logits` 严格依次执行 Repetition Penalty（CTRL 正负符号分支）→ Frequency/Presence Penalty → Temperature（`0.0` 退化贪心）→ Top-k → Top-p（Nucleus 含首个越界词）→ Min-p（相对峰值阈值）→ 稳定 Softmax 重归一化与自然对数熵 `entropy`；每步截断均保底 `min_tokens_to_keep`，平分按 `token_id` 升序。
- **Mirostat v2（Basu 2021 Algorithm 2）**：基于初始分布比特惊奇度 `-log2(p_i) <= mu` 截断（至少保留 1 词），在重归一化采样分布上计算所选词的观测惊奇度并更新 `mu`；若指定 `chosen_token_id` 已被截断则返回 `ok: false, error_code: "TOKEN_PRUNED"`。
- 候选按 `(-prob, token_id)` 排序，浮点保留 `6` 位小数。

## 输出契约

- `process_logits`: `{"op": "process_logits", "candidates": [{"token_id": int, "logit": float, "prob": float}], "entropy": float}`
- `mirostat_v2`: `{"op": "mirostat_v2", "ok": bool, "error_code": str|None, "mu_before": float, "mu_after": float|None, "observed_surprisal": float|None, "candidates": [{"token_id": int, "prob": float}]}`
