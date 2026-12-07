# rougebleu — BLEU 与 ROUGE 文本生成评测指标引擎

纯 Python 3.9+ 标准库实现的 LLM 文本生成评测指标计算工具，支持多参考 Corpus BLEU（Papineni et al. / Chen & Cherry 平滑）与 ROUGE-1 / ROUGE-2 / ROUGE-L / ROUGE-Lsum（Lin 2004）。

## CLI 契约

```bash
python3 -B rougebleu_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- `name` 为非空字符串，`operations` 为非空列表；`samples` 为非空样本列表，每条含字符串 `candidate` 与非空字符串列表 `references`。
- `bleu`：`max_n` 为 `1..4` 严格整数（默认 `4`）；`smoothing` 为 `"none"`、`"floor"`、`"add1"` 或 `"exp"`（默认 `"none"`）；`epsilon` 为正有限数值（默认 `0.1`）；`lowercase` 为布尔（默认 `false`）。
- `rouge`：`metrics` 为非空子集列表（元素取自 `"rouge1"`, `"rouge2"`, `"rougeL"`, `"rougeLsum"`）；`lowercase` 为布尔（默认 `false`）。

## 指标计算

- 按空白分词；`rougeLsum` 按换行区分句子。启用 `lowercase` 时转小写。
- Corpus BLEU 遵循 Papineni et al. 2002 的多参考裁剪精度和简短惩罚。有效参考取最接近候选的长度，等距取较短参考。
- 支持 Chen & Cherry 2014 平滑：`none` 关闭，`floor` 为 Method 1，`add1` 为 Method 2，`exp` 为 Method 3。
- ROUGE 遵循 Lin 2004，覆盖 n-gram 重叠、整段 LCS 与按句计算的联合 LCS。
- 每项 ROUGE 独立选择 F1 最高的参考，平局取召回率最高者；样本间取宏平均。

## 输出契约

- `bleu` 返回 `{op:"bleu", score:float, bp:float, precisions:list[float], cand_len:int, ref_len:int}`。
- `precisions` 按 n-gram 阶数从 1 到 `max_n` 升序排列。
- `rouge` 返回 `{op:"rouge", scores:dict[str, Score]}`，按所请求的指标排列。
- `Score` 为 `{precision:float, recall:float, f1:float}`。
- 报告和操作结果按输入顺序排列，无效报告的 `results` 为 `[]`；所有浮点指标保留 6 位小数（`round(x, 6)`）。
