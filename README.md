# zanzibar — Google Zanzibar ReBAC 关系图权限检查与环路诊断引擎

纯 Python 3.9+ 标准库实现的 Google Zanzibar 风格关系型访问控制（ReBAC）权限引擎，支持 Userset Rewrite 表达式（`this`/`computed_userset`/`tuple_to_userset`/`union`/`intersection`/`exclusion`）、同类型通配符主体、递归环路防爆栈诊断与可访问对象反查。

## CLI 契约

```bash
python3 -B zanzibar_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`namespaces`（`dict[obj_type, dict[relation, rewrite_node]]`）、可选 `tuples`（初始元组列表）、可选 `max_depth`（正严格整数，默认 `16`）与非空 `operations` 列表：
  - 元组格式：`{"object": "type:id", "relation": str, "subject": "type:id" | "type:*" | "type:id#rel"}`；
  - `rewrite_node` 支持：
    - `{"op": "this"}`
    - `{"op": "computed_userset", "relation": str}`
    - `{"op": "tuple_to_userset", "tupleset": str, "computed_userset": str}`
    - `{"op": "union", "children": [node, ...]}`
    - `{"op": "intersection", "children": [node, ...]}`
    - `{"op": "exclusion", "base": node, "subtract": node}`
  - `operations` 支持：`write`（含 `tuple`）、`delete`（含 `tuple`）、`check`（`object`, `relation`, `subject`）、`list_objects`（`object_type`, `relation`, `subject`）。

## Zanzibar ReBAC 核心规范

- **`this` 直接与间接展开**：检查 `(obj, rel)` 的直接元组；若查询主体 `s_type:s_id` 精确匹配某元组主体或匹配同类型通配符 `s_type:*` 即放行；若元组主体为间接 Userset `u_obj#u_rel`，递归检查 `check(u_obj, u_rel, subject)`。
- **表达式求值与短路**：
  - `computed_userset`：在同一对象上递归求值指定 `relation`；
  - `tuple_to_userset`：查 `(obj, tupleset)` 的直接元组，仅沿无 `#` 且非通配符的目标对象引用 `t_type:t_id` 递归求值 `(t_obj, computed_userset)`（若目标类型或其关系未定义则跳过该目标）；
  - `union` 按序遇 `true` 短路；`intersection` 空列表为 `false`，按序遇 `false` 短路；`exclusion` 当 `base` 为 `true` 且 `subtract` 为 `false` 时放行（`base` 为 `false` 短路跳过 `subtract`）。
- **路径级环路与深度诊断**：
  - 环路检测须基于**当前递归调用路径栈**（不得用全局 `visited` 误剪菱形 DAG 合法分支）；当 `(obj, rel)` 再次出现在当前路径栈时，记录诊断 `CYCLE_DETECTED` 并将该分支返回 `false`；
  - 递归进入 `(obj, rel)` 求值深度超过 `max_depth` 时，记录 `MAX_DEPTH_EXCEEDED` 并返回 `false`；
  - 顶层 `check` 若对象类型未在 `namespaces` 中定义记 `UNKNOWN_NAMESPACE`，关系未定义记 `UNKNOWN_RELATION`，返回 `allowed: false`。
- **可访问对象列举（`list_objects`）**：在当前元组库中收集所有出现过的该 `object_type` 对象（含作为 `object` 或元组直接对象引用出现的对象），逐一执行 `check`，返回所有 `allowed == true` 的对象（格式 `"type:id"`，去重升序）。

## 输出契约

- `write`：`{"op": "write", "added": bool, "tuple_count": int}`
- `delete`：`{"op": "delete", "removed": bool, "tuple_count": int}`
- `check`：`{"op": "check", "allowed": bool, "diagnostics": [str]}`（`diagnostics` 去重升序）
- `list_objects`：`{"op": "list_objects", "objects": [str]}`
