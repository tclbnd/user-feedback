# entgraph · 知识图谱实体归并

等价语义参考 OWL 2 RDF-Based Semantics §5.10 的 `owl:sameAs`，三元组参考 RDF 1.1 Concepts §3。

## 命令行

```bash
python3 -B entgraph_check.py <input.json> [input.json ...]
```

stdout 为按输入顺序排列的 JSON 数组。无参数退出 `2`，文件、JSON 或 Schema 有误退出 `1`，其余退出 `0`。操作拒绝记入 `op_errors`。

## 输入

- 文档 `{name, entities, attributes?, edges?, ops?}`，带问号的数组默认空。
- 实体 `{entity_id, type}`
- 属性 `{entity_id, key, value, updated_at, priority?}`，`value` 为 JSON 标量，`priority` 默认 `0`。
- 边 `{src, rel, dst}`
- 操作以 `op` 标记。`same_as {merge_id, pairs}`、`split {merge_id}`、`query {from, k?, rels?}`，`k` 默认 `2`、上限 `6`。

## 输出

- 报告 `{file, name, valid, error, entities, edges, stats, queries, op_errors}`，输入无效时后五项为 `null`。
- 实体 `{entity_id, type, members, attributes: {key: {value, source, updated_at}}}`
- 边 `{src, rel, dst}`、统计 `{active_merges, self_loops_dropped, duplicate_edges_dropped}`
- 查询 `{index, start, k, nodes: [{entity_id, depth}]}`、操作错误 `{index, code}`
- 规范 ID 为类内最小 ID。属性取最大的 `(updated_at, priority, entity_id)`。
- 实体及成员按 ID、边按 `(src, rel, dst)`、查询节点按 `(depth, entity_id)` 升序。

## 错误码

`ALREADY_SPLIT, DEPTH_LIMIT, DUPLICATE_MERGE_ID, TYPE_CONFLICT, UNKNOWN_ENTITY, UNKNOWN_MERGE_ID`
