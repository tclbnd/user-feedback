# tokalign — 分词器归一化偏移追踪与子词 BIOES 标记对齐诊断

纯 Python 3.9+ 标准库实现的分词偏移追踪与序列标记诊断引擎，支持 Unicode NFKC / 去音标 / 小写变长映射追踪、WordPiece 子词切分、字符区间到子词 BIO/BIOES 双向对齐及边界冲突与非法转移诊断。

## CLI 契约

```bash
python3 -B tokalign_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`vocab`（非空字符串词表）、可选 `continuing_prefix`（默认 `"##"`）、可选 `unk_token`（默认 `"[UNK]"`）及非空 `operations` 列表：
  - `tokenize`：`text`（字符串），可选 `nfkc`（默认 `false`）、`strip_accents`（默认 `false`）、`lowercase`（默认 `false`）、`add_special_tokens`（默认 `false`）。
  - `align_entities`：参数同 `tokenize`，增加 `entities`（`[{"start": int, "end": int, "label": str}]`）、`scheme`（`"BIO"` | `"BIOES"`）、可选 `overlap_policy`（`"strict"` | `"partial"`，默认 `"strict"`）。
  - `decode_tags`：`text`（字符串）、`offsets`（`[[start, end], ...]`）、`tags`（`[str]`，长度须等于 `offsets`）、`scheme`（`"BIO"` | `"BIOES"`）。

## 核心规范

- **变长归一化偏移追踪**：
  - 管线固定顺序：`nfkc` → `strip_accents` → `lowercase`。
  - `nfkc` 按「基底字符 + 后续连续组合音标（Unicode 类别 `Mn`）」成组执行 NFKC，组内产物均继承该组原串区间 `[orig_start, orig_end)`（例如连字 `ﬁ` 展开为 `f`,`i` 均映射回原 1 码点，组合序列 `e\u0301` 合并为 `é` 映射回原 2 码点）。
  - `strip_accents` 对每字符做 NFD 后剔除 `Mn` 类别；`lowercase` 按 Python `str.lower()` 展开（如 `\u0130` 变为两字符且均继承原跨度）。
- **预分词与 WordPiece**：
  - 空白字符作为分隔符跳过；非空白串中，Unicode 标点（类别 `P*` 或 ASCII 标点）与 CJK 汉字（`\u4e00`–`\u9fff`）各拆为独立预词元，其余连续字符合并为一个预词元。
  - 每个预词元执行最长前缀贪心匹配（首段查 `sub`，后续段查 `continuing_prefix + sub`）；若任意一步无法匹配，整个预词元回退为单个 `unk_token`（偏移覆盖整词原串跨度）。
  - `add_special_tokens=true` 时首尾包裹 `[CLS]` 与 `[SEP]`，偏移为 `[0, 0]`，`is_special: true`。
- **正向对齐（`align_entities`）与诊断**：
  - 校验实体：`start < 0` 或 `end > len(text)` 或 `start >= end` 记 `OUT_OF_BOUNDS` 并跳过；剩余实体按 `(start, end)` 排序，若 `cur.start < prev.end` 记 `OVERLAPPING_ENTITIES` 并跳过当前实体。
  - 匹配非特殊 token：`strict` 要求 `tok_start >= e_start and tok_end <= e_end`；`partial` 要求 `tok_start < e_end and tok_end > e_start`。若已被前置实体占用则记 `TOKEN_CONFLICT` 并跳过该 token。
  - 实体最终无匹配 token 记 `UNMATCHED_ENTITY`；覆盖首尾与实体 `[e_start, e_end)` 不完全相等记 `MISALIGNED_BOUNDARY`。
  - 标签规则：特殊 token 为 `"SPECIAL"`，非实体为 `"O"`；`BIO` 用 `B-`/`I-`；`BIOES` 单 token 用 `S-`，多 token 用 `B-`/`I-`/`E-`。
- **逆向解码（`decode_tags`）与非法转移诊断**：
  - 跳过 `"SPECIAL"` 与 `"O"`（若此前处于未闭合实体且 `scheme=="BIOES"`，记 `ILLEGAL_TRANSITION` 并于上一 token 处强制闭合）。
  - 遇到 `I-X` / `E-X` 时，若无活跃实体或类型不等于 `X`，记 `ILLEGAL_TRANSITION`（若此前存在未闭合实体先闭合），并以当前 token 作为新实体起点（`E-X` 立即单 token 闭合）；遇到 `B-X`/`S-X` 时若此前存在未闭合实体且 `scheme=="BIOES"` 记 `ILLEGAL_TRANSITION` 并闭合前实体；序列末尾仍有未闭合实体且 `scheme=="BIOES"` 时记 `ILLEGAL_TRANSITION` 并闭合。

## 输出契约

- `tokenize`：`{"op": "tokenize", "tokens": [{"token": str, "offset": [int, int], "is_special": bool}]}`
- `align_entities`：`{"op": "align_entities", "tokens": [...], "tags": [str], "issues": [{"code": str, "index": int, "detail": str}]}`
- `decode_tags`：`{"op": "decode_tags", "entities": [{"start": int, "end": int, "label": str, "text": str}], "issues": [{"code": str, "index": int, "detail": str}]}`
