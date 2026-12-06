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

## 归并回放与撤回审计

归并状态不是按操作顺序覆盖的单层别名指针，而是一条 append-only 的归并日志：每个被接受的 `same_as` 成为一条 merge record（`merge_id` + `pairs`），`split` 只把对应记录标记为撤回；实体等价类（对应 OWL `sameAs` 的自反/对称/传递闭包）始终由并重放所有**活跃**记录、经并查集重建，规范 ID 取类内最小 ID。这样撤回链条中的一条错误关联时，同批已确认的其他关联仍然保留，且每次撤回都可重放核对。

```bash
# 回放故事夹具：打印归并日志、逐步档案/关系快照、每个 split 的前后对照，
# 并把最终回放与文档内 manual_ledger 对照（全部 PASS 退出 0，台账不符退出 2）
python3 -B replay_merge.py fixtures/customer_channels.json
python3 -B replay_merge.py <input.json> --json
```

编程接口（`entgraph/replay.py`）：

- `replay_timeline(doc)`：返回 `journal`（每条记录的 `active/withdrawn` 状态）、`initial_snapshot` 与每个 op 的 `timeline` 快照（`entities/edges/stats`）。
- `split_audits(doc)`：对每个 `split` 返回 `{index, merge_id, code, before, after}`，`before/after` 即撤回前后的档案与关系快照；被拒绝的 split（`ALREADY_SPLIT/UNKNOWN_MERGE_ID`）前后快照相同并带 `code`。
- `ledger_checks(doc)`：对照文档可选的 `manual_ledger` 块逐项校验，返回 `{ok, checks}`。
- `entgraph.engine.CaseRunner` 暴露 `journal`、`withdrawn` 与逐步 `timeline`，`evaluate_case` 是其最终报告的薄封装。

复现 D40 偏差的单元测试：`tests/test_merge_replay.py`（故事夹具 `fixtures/customer_channels.json`：App/Web/热线多账号归并、错误关联撤回后联系人和所属机构回到人工台账）与 `tests/test_strict_contract.py`（六个错误码、BFS `k/rels`、规范 ID、属性排名与边统计契约）。运行全部测试：

```bash
python3 -B -m unittest discover -s tests
```
