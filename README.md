# weralign — ASR 语音识别 WER / CER / MER / WIL 评测与混淆对齐诊断引擎

纯 Python 3.9+ 标准库实现的语音识别评测与误差诊断引擎，遵循 NIST SCLITE 与 Morris et al. 2004 规范，支持中英混合归一化、词/字级最小编辑距离对齐、语料微平均四指标计算与混淆及幻觉退化诊断。

## CLI 契约

```bash
python3 -B weralign_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）与非空 `operations` 列表，每项为 `evaluate`：
  - `unit`（`"word"` | `"char"`）、可选 `normalize`（默认 `true`）、可选 `strip_diacritics`（默认 `false`）、可选 `remove_fillers`（字符串列表，默认 `[]`）；
  - `pairs`（非空列表），每项含 `utt_id`（非空字符串）、`reference`（字符串）、`hypothesis`（字符串）。

## 评测与诊断规范（NIST SCLITE / Morris et al. 2004）

- **归一化与切分**：`normalize=true` 时转小写、可选去重音（NFD 剔除 `Mn`）并将 Unicode 标点/符号（类别 `P*`/`S*`）视作分隔空白；`unit="word"` 按拉丁/数字连续词元及独立 CJK 汉字切分并剔除 `remove_fillers`（不区分大小写）；`unit="char"` 剔除空白后逐字符切分。
- **编辑距离与四指标（Morris et al. 2004）**：统计每句最小编辑距离的 `hits(H)`、`substitutions(S)`、`deletions(D)`、`insertions(I)`（回溯同分优先级：`equal/sub > del > ins`）。按 Morris et al. 2004 计算 `error_rate`（WER/CER）、`mer`、`wip`、`wil`（当 `N_ref == 0` 且 `N_hyp == 0` 时错误率全 `0.0`、`wip = 1.0`；`N_ref == 0` 且 `N_hyp > 0` 时 `error_rate = null`、`mer = 1.0`、`wil = 1.0`、`wip = 0.0`）。语料级指标须基于全语料累加的 `H, S, D, I` 计算（微平均）。
- **混淆与诊断码（`diagnostics` 去重升序）**：汇总全部替换/删除/插入频次（按 `(-count, key)` 排序）；存在空参考记 `EMPTY_REFERENCE`；存在单句 `I >= 3` 且 `I > 2 * max(1, N_ref)` 记 `HALLUCINATION_RISK`；语料级 `N_ref > 0` 且 `D / N_ref > 0.3` 记 `HIGH_DELETION_RATE`。输出浮点保留 `6` 位小数。

## 输出契约

每个操作返回：
`{"op": "evaluate", "unit": str, "counts": {"H": int, "S": int, "D": int, "I": int}, "error_rate": float|null, "mer": float, "wip": float, "wil": float, "substitutions": [{"ref": str, "hyp": str, "count": int}], "deletions": [{"token": str, "count": int}], "insertions": [{"token": str, "count": int}], "per_utterance": [{"utt_id": str, "H": int, "S": int, "D": int, "I": int, "error_rate": float|null}], "diagnostics": [str]}`
