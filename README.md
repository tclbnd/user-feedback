# sinkhornot — Cuturi 2013 熵正则平衡与非平衡最优传输引擎

纯 Python 3.9+ 标准库实现的熵正则最优传输（Optimal Transport）求解引擎，遵循 Cuturi 2013 (Sinkhorn-Knopp)、Peyré & Cuturi 2019 (Log-Domain Stabilization) 与 Chizat et al. 2018 (Unbalanced KL-OT) 规范。

## CLI 契约

```bash
python3 -B sinkhornot_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `balanced_ot`: `{"op": "balanced_ot", "a": [float], "b": [float], "cost": [[float]], "eps": float, "max_iter": int, "tol": float, "normalize_marginals": bool}`（后三项可选，默认 `500`、`1e-9`、`false`）。
- `unbalanced_ot`: `{"op": "unbalanced_ot", "a": [float], "b": [float], "cost": [[float]], "eps": float, "reg_m": float, "max_iter": int, "tol": float}`（后两项可选，默认 `500`、`1e-9`）。

## 求解规范（Cuturi 2013 / Peyré & Cuturi 2019 / Chizat 2018）

- **平衡 OT（Log-Domain Sinkhorn）**：校验维数匹配（`SHAPE_MISMATCH`）、非负正总质量（`INVALID_MARGINAL`）与单位和（`UNNORMALIZED_MARGINAL`，除非 `normalize_marginals=true`）；在对数域对正支撑集执行稳定 Sinkhorn 迭代（兼容零质量支撑与极小 `eps` 无下溢），以行列边际最大 L1 误差 `<= tol` 为收敛条件，输出传输矩阵 `plan`、传输成本 `<P, C>`、自然对数熵 `H(P)` 与正则目标 `<P, C> - eps * H(P)`。
- **非平衡 KL-OT（Chizat et al. 2018）**：允许非等质量边缘分布，以缩放系数 `reg_m / (reg_m + eps)` 执行对数域对偶更新，以势向量最大无穷范数步差 `<= tol` 收敛，输出传输矩阵 `plan`、总质量 `total_mass`、传输成本与广义 KL 散度 `kl_row`、`kl_col`。
- 浮点统一保留 `6` 位小数。

## 输出契约

- `balanced_ot`: `{"op": "balanced_ot", "ok": bool, "error_code": str|None, "plan": [[float]], "transport_cost": float|None, "entropy": float|None, "regularized_cost": float|None, "marginal_err": float|None, "converged": bool|None, "iterations": int}`
- `unbalanced_ot`: `{"op": "unbalanced_ot", "ok": bool, "error_code": str|None, "plan": [[float]], "total_mass": float|None, "transport_cost": float|None, "kl_row": float|None, "kl_col": float|None, "converged": bool|None, "iterations": int}`
