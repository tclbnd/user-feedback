# shapgame — Exact Shapley / KernelSHAP 与交互效应归因解释引擎

纯 Python 3.9+ 标准库实现的合作博弈与可解释 AI 特征归因引擎，遵循 Shapley 1953、Grabisch & Roubens 1999 与 Lundberg & Lee 2017 (SHAP) 规范。

## CLI 契约

```bash
python3 -B shapgame_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `exact_shapley`: `{"op": "exact_shapley", "features": [str], "coalitions": {str: float}}`（`features` 含 `1..8` 个唯一特征名；`coalitions` 键为空串 `""` 或逗号分隔特征名，顺序无关）。
- `kernel_shap`: `{"op": "kernel_shap", "features": [str], "base_value": float, "full_value": float, "samples": [{"mask": [0|1], "value": float}]}`。

## 归因规范（Shapley 1953 / Grabisch 1999 / Lundberg & Lee 2017）

- **Exact Shapley 与二阶交互**：要求 `coalitions` 覆盖全部 `2^M` 个子集（缺失或含未知特征报 `INCOMPLETE_COALITIONS`）；按精确阶乘权重计算一阶 Shapley 值 `shapley_values` 与 Grabisch & Roubens 1999 二阶 Shapley Interaction Index `interactions`（按 `features` 下标 `i < j` 升序），并检测满足 Dummy 公理的 `dummy_features`、满足 Symmetry 公理的 `symmetric_pairs` 及效率残差 `efficiency_residual = abs(sum(phi) - (full_value - base_value))`。
- **KernelSHAP（Lundberg & Lee 2017 §4）**：剔除全 0 与全 1 掩码，以 Shapley 核权重求解精确满足效率约束 `sum(phi) = full_value - base_value` 的带约束加权最小二乘闭式解；样本秩不足或掩码长度不符分别报 `RANK_DEFICIENT` / `INVALID_MASK`。
- 浮点统一保留 `6` 位小数。

## 输出契约

- `exact_shapley`: `{"op": "exact_shapley", "ok": bool, "error_code": str|None, "base_value": float|None, "full_value": float|None, "shapley_values": {str: float}, "efficiency_residual": float|None, "dummy_features": [str], "symmetric_pairs": [[str, str]], "interactions": [{"pair": [str, str], "value": float}]}`
- `kernel_shap`: `{"op": "kernel_shap", "ok": bool, "error_code": str|None, "shapley_values": {str: float}, "efficiency_residual": float|None, "used_samples": int}`
