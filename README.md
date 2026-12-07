# evalrater · 多评委打分一致性审计

参照 Krippendorff (2011) *Computing Krippendorff's Alpha-Reliability*、Fleiss (1971) 与 Dawid & Skene (1979)。

## 命令行

```bash
python3 -B evalrater_check.py <input.json> [...]
```

stdout 为与参数同序的 JSON 数组；无参数退出 `2`，全部合法退出 `0`，文件、JSON、Schema 错误退出 `1`。

## 输入

- 顶层 `{name, categories, raters, items}`，可选 `metric: nominal|ordinal|interval`（默认首项）与 `dawid_skene: {max_iter: 50, tol: 1e-6, smoothing: 0.01, min_accuracy: 0.6}`，各层未知字段均拒绝。
- `categories` 至少 2 个且不重复，顺序即等级顺序；`interval` 时须为有限数，否则为非空字符串或整数。
- `raters` 为不重复的非空字符串；`items[i]` 为 `{id, labels}`，`id` 唯一，`labels` 与 `raters` 等长，元素为 `null`（缺失）或值与类型都相同的类别。

## 口径

- Alpha 按 Krippendorff 2011 的重合矩阵定义，`ordinal`、`interval` 取该文对应的距离度量。
- Fleiss 只用至少有 1 个标签的样本，各样本标签数须相同。
- Dawid-Skene 只用至少有 1 个标签的样本，初始后验为各样本得票比例，每轮先 M 步后 E 步；M 步对先验和混淆矩阵的每个计数加 `smoothing` 再归一化；从第 2 轮起，若 M 步后先验与混淆矩阵各元素的最大变化 < `tol` 即收敛，完成本轮 E 步后停止。
- `label` 取后验最大类，`majority` 取得票最多类，同分取 `categories` 中靠前者；评委 `accuracy` 为先验加权的混淆矩阵对角线之和。

## 输出

- 报告 `{file, name, valid, error, alpha, fleiss, dawid_skene}`，无效时后三项为 `null`。
- `alpha`: `{metric, value, status, units, pairable, d_o, d_e}`，`units`、`pairable` 为可配对样本数及其标签总数。
- `fleiss`: `{value, status, items, raters, p_bar, p_e}`。
- `status` 取 `ok`、`no_pairable`（无可配对标签）、`no_variation`（期望分歧为 0）、`unequal_raters`（仅 Fleiss）；非 `ok` 时 `value` 为 `null`，算不出的分量同样为 `null`。
- `dawid_skene`: `{iterations, converged, prior, items: [{id, label, confidence, majority}], raters: [{id, labels, accuracy, status}], changed}`，`prior` 与 `categories` 同序，全缺失样本的各字段为 `null`，`changed` 列出 `label` 与 `majority` 不同的样本 id。
- 评委 `status`：无标签为 `absent`（`accuracy` 为 `null`），`accuracy` 低于 1/类别数为 `adversarial`，低于 `min_accuracy` 为 `low`，否则为 `ok`。
- 数值保留 6 位小数。
