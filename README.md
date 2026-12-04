# nerseqeval — CoNLL-2003 / seqeval 命名实体序列切块与评测诊断引擎

纯 Python 3.9+ 标准库实现的命名实体识别（NER）序列切块、非法转移诊断与实体级评测引擎，遵循 CoNLL-2003 与 Nakayama `seqeval` 规范，支持 `IOB1`、`IOB2` 与 `IOBES` 体系。

## CLI 契约

```bash
python3 -B nerseqeval_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项为 `evaluate`：
- `scheme`（`"IOB1"` | `"IOB2"` | `"IOBES"`）、可选 `strict`（默认 `false`）；
- `sequences`（非空列表），每项含非空字符串 `seq_id`、`gold`（`[str]`）、`pred`（`[str]`）。

## 切块、评测与诊断规范（CoNLL-2003 / seqeval）

- **标签与切块**：合法标签为 `"O"` 或 `<prefix>-<type>`（`IOB1`/`IOB2` 前缀仅 `B`/`I`，`IOBES` 仅 `B`/`I`/`E`/`S`）；长度不等报 `LENGTH_MISMATCH`，标签非法报 `INVALID_TAG`。严格区分三种体系在宽容（`strict=false`）与严格（`strict=true`）模式下的实体起止、闭合与非法转移切块规则。
- **实体级评测**：基于 `(seq_idx, entity_type, start, end)` 精确跨度匹配计算每类实体（出现于 `gold` 或 `pred` 的全部类型升序）的 `tp`/`fp`/`fn`/`support`/`precision`/`recall`/`f1`，以及 `micro`、`macro`、`weighted`（按 `support` 加权）三套聚合指标（`0/0` 归 `0.0`，保留 `6` 位小数）。
- **诊断码（`diagnostics` 去重升序）**：`ILLEGAL_TRANSITION`、`UNCLOSED_ENTITY`、`EMPTY_GOLD_ENTITIES`、`BOUNDARY_ONLY_MISMATCH`。

## 输出契约

- `{"op": "evaluate", "ok": bool, "error_code": str|None, "scheme": str, "strict": bool, "micro": {"precision": float, "recall": float, "f1": float}, "macro": {"precision": float, "recall": float, "f1": float}, "weighted": {"precision": float, "recall": float, "f1": float}, "per_type": {type: {"tp": int, "fp": int, "fn": int, "support": int, "precision": float, "recall": float, "f1": float}}, "diagnostics": [str]}`
