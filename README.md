# ndcgmap — Järvelin & Kekäläinen 2002 / TREC 信息检索排序评测引擎

纯 Python 3.9+ 标准库实现的信息检索与推荐排序评测引擎，遵循 Järvelin & Kekäläinen 2002 与 TREC 评测规范，计算多查询 `DCG/IDCG/NDCG@k`、`MAP@k`、`MRR@k`、`P@k`、`R@k` 与异常诊断。

## CLI 契约

```bash
python3 -B ndcgmap_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项为 `evaluate`：
- `k`（正整数）、可选 `gain_mode`（`"exp"` | `"linear"`，默认 `"exp"`）、可选 `rel_threshold`（正数，默认 `1`）；
- `queries`（非空列表），每项含非空字符串 `query_id`、`qrels`（`{doc_id: number}` 字典）、`ranking`（`[doc_id]` 字符串列表）。

## 评测与诊断规范（Järvelin & Kekäläinen 2002 / TREC）

- **增益与折损**：支持指数增益（`2^g - 1`）与线性增益（`g`），负相关性分按 `0` 钳制；位置 `rank`（1-based）折损因子为 `1 / log2(rank + 1)`；`IDCG@k` 取 `qrels` 中全部正相关文档降序前 `k` 项。
- **重复文档与二值指标**：`ranking` 中重复出现的 `doc_id` 保留原排名槽位且仅首次计入相关/增益，后续视为不相关；二值相关判定为 `grade >= rel_threshold`；`P@k` 分母恒为 `k`，`AP@k` 分母为 `min(R, k)`（无相关文档时相关指标归 `0.0`）；语料级 `macro` 为各查询指标算术均值，浮点保留 `6` 位小数。
- **诊断码（`diagnostics` 去重升序）**：`DUPLICATE_RANKED_DOC`、`NO_RELEVANT_DOCS`、`SHORT_RANKING`、`NEGATIVE_GRADE_CLAMPED`。

## 输出契约

- `{"op": "evaluate", "k": int, "gain_mode": str, "macro": {"ndcg": float, "map": float, "mrr": float, "precision": float, "recall": float}, "per_query": [{"query_id": str, "dcg": float, "idcg": float, "ndcg": float, "ap": float, "rr": float, "precision": float, "recall": float}], "diagnostics": [str]}`
