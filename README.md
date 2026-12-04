# crdtops — 分布式无冲突复制数据类型（PN-Counter / LWW-Set / OR-Set）合并引擎

纯 Python 3.9+ 标准库实现的状态型无冲突复制数据类型（State-based CvRDT，Shapiro et al. 2011）多副本仿真与代数性质验证引擎，支持 PN-Counter、带复合时间戳与偏置仲裁的 LWW-Element-Set 以及 Add-Wins 因果标签 OR-Set。

## CLI 契约

```bash
python3 -B crdtops_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`crdt_type`（`"pn_counter"` | `"lww_set"` | `"or_set"`）、`replicas`（非空无重复副本 ID 列表）、可选 `lww_bias`（`"add"` | `"remove"`，默认 `"add"`）与非空 `operations` 列表：
  - `pn_counter` 操作：`inc`（`replica`, `delta > 0`）、`dec`（`replica`, `delta > 0`）；
  - `lww_set` 操作：`add`（`replica`, `element`, `ts`）、`remove`（`replica`, `element`, `ts`），`ts` 为非负严格整数；
  - `or_set` 操作：`add`（`replica`, `element`）、`remove`（`replica`, `element`）；
  - 通用操作：`merge`（`src`, `dst`，单向将 `src` 状态合并进 `dst`，不改 `src`）、`query`（`replica`）、`verify_laws`（`replicas`: 2 或 3 个副本 ID，不修改任何副本状态）。

## CvRDT 状态合并规范

- **PN-Counter**：每副本维护 `P[r]` 与 `N[r]` 非负计数；`inc`/`dec` 仅递增本副本对应分量；`merge` 对所有分量取逐副本最大值 `max(dst, src)`；查询值为 `sum(P) - sum(N)`。
- **LWW-Element-Set**：每副本维护 `add_set[elem]` 与 `rem_set[elem]`，各自记录最大复合键 `(ts, replica_id)`（按 Python 元组字典序比较，保留完整墓碑不删除旧记录）。`merge` 分别对 `add_set` 与 `rem_set` 逐元素取最大复合键。元素有效当且仅当存在于 `add_set` 且满足：未在 `rem_set` 中，或 `add_key > rem_key`，或 `add_key == rem_key` 且 `lww_bias == "add"`。
- **OR-Set（Observed-Remove / Add-Wins）**：每副本维护单调递增序号 `seq`（从 1 开始），`add` 生成唯一因果标签 `f"{replica}:{seq}"` 写入 `elements[elem]`；`remove` 仅将**本副本当前观测到**的 `elements[elem]` 标签移入 `tombstones` 并清除本地可见标签（绝不影响其他副本并发新增的未观测标签）。`merge` 取 `tombstones = dst.tombstones | src.tombstones` 与 `elements[e] = (dst.elements[e] | src.elements[e]) - tombstones`。
- **错误与代数验证**：引用未注册副本或操作与 `crdt_type` 不匹配返回 `ok: false` 与对应 `error_code`（`UNKNOWN_REPLICA` / `UNSUPPORTED_OP`）。`verify_laws` 在深拷贝上校验幂等律 `merge(A, A) == A`、交换律 `merge(A, B) == merge(B, A)` 与结合律（3 副本时 `merge(merge(A, B), C) == merge(A, merge(B, C))`，比较完整内部状态相等与查询值相等）。

## 输出契约

- 变更与 `query`：`{"op": str, "ok": bool, "error_code": str|null, "replica": str, "value": int|[str]|null}`（集合按字符串升序，`merge` 的 `replica` 为 `dst`）
- `verify_laws`：`{"op": "verify_laws", "ok": bool, "error_code": str|null, "idempotent": bool|null, "commutative": bool|null, "associative": bool|null, "merged_value": int|[str]|null}`
