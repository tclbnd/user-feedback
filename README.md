# graphrag · 图谱检索上下文

图谱局部检索与社区报告参考 Edge 等（arXiv:2404.16130）及 Microsoft GraphRAG 文档。

## 命令行

```bash
python3 -B graphrag_check.py <input.json> [input.json ...]
```

stdout 为按输入顺序排列的 JSON 数组。无参数退出 `2`，文件、JSON 或 Schema 有误退出 `1`，其余退出 `0`。

## 输入

- 顶层 `{name, directed?, decay?, entities, relations, communities, chunks, queries}`
- 实体 `{id, text}`
- 关系 `{id, source, target, weight, text}`
- 社区 `{id, level, parent, rank, entities, text}`
- 文本块 `{id, text, entities}`
- 查询 `{id, seeds, budget, max_hops?, community_level?}`
- `directed` 默认 `false`，`max_hops` 默认 `2`，`community_level` 默认 `1`。同类 ID 唯一，引用指向已声明的条目。

## 输出

- 报告 `{file, name, valid, error, queries}`，无效输入的 `queries` 为 `null`。
- 查询 `{id, entities, context, used_tokens, skipped}`
- 实体 `{id, hops, score}`，排序键为分数降序、跳数升序、ID 升序。
- 证据 `{kind, id, priority, tokens, truncated, text}`，同优先级按类别 `entity, relation, community, chunk`、ID 升序。
- `skipped` 项用 `kind:id` 表示。分数与优先级保留六位小数。

概念索引：带权路径及折减、社区层级、证据融合、UTF-8 字节预算。

## 实现约定（复核可核对）

`graphrag/engine.py` 在原一跳回放之上实现了上述契约，关键确定性规则如下：

- **多跳局部检索**：从查询 `seeds` 出发沿引用图扩展，`max_hops` 默认 `2`；`directed` 为 `true` 时只沿 `source → target` 方向，默认无向。实体的 `hops` 是距任一种子的最短边数（BFS）；`score` 取长度不超过 `max_hops` 的所有路径中的最佳折减加权值 `∏(edge.weight) · decay^path_length`，种子恒为 `1.0`；顶层 `decay` 缺省为 `1.0`。
- **证据融合**：候选包含四种类别——到达实体的原文（优先级取实体 `score`）、两端均在到达集合内的关系引文（优先级取关系 `weight`）、按 `community_level` 沿 `parent` 层级投影选出的社区摘要（优先级取社区 `rank`）、与到达实体相连的文本块（优先级取关联实体的最高 `score`）。候选先按六位小数舍入，再按优先级降序、类别顺序 `entity, relation, community, chunk`、ID 升序排列。
- **UTF-8 字节预算**：每条证据的 `tokens` 为其文本的 UTF-8 字节数（中文每字 3 字节），`used_tokens` 为实际装入证据包的字节合计且等于包内 `tokens` 之和；装不下的条目按遍历顺序记入 `skipped`，形式为 `kind:id`，随后继续尝试更小的条目（尽力填充）。`truncated` 恒为 `false`——证据以整条为单位取舍，被拒条目全部通过 `skipped` 可追查。
- **校验**：同类 ID 唯一；关系端点、社区父节点与成员、文本块实体、查询种子都必须指向已声明条目；结构或引用错误抛出 `CaseError`（`ValueError` 子类），CLI 报告 `valid:false`、`queries:null` 并以退出码 `1` 结束。

## 复核回归

```bash
# 全量回归（原有 3 条 + 新增中文回放回归 16 条）
python3 -m unittest discover -s tests -v

# 只跑中文制度问答回放的黄金回归，可重复核对同一份结果
python3 tests/test_replay_regression.py

# 用命令行复核新增的中文制度回放材料（含中文原文与 skipped 标识）
python3 -B graphrag_check.py fixtures/institution_replay.json
```

新增材料：

- `fixtures/institution_replay.json`：以仓库回放材料为起点编写的《员工考勤与休假管理制度》中文案例，含多跳引用链（第8条 → 年休假概念 → 两跳外的第9条 → 未休补偿）、三级社区层级与两段回放原文；`iq1` 冻结 950 字节预算下的完整证据包，`iq2` 覆盖小额度、一跳、0 级社区切片。
- `fixtures/invalid_graphrag.json`：引用未声明实体的无效案例，用于核对退出码 `1` 与 `queries:null`。
- `tests/test_replay_regression.py`：冻结 `iq1` 的完整黄金结果（实体分数/跳数、证据顺序、字节占用、跳过清单与中文原文），并对 `fixtures/basic_graphrag.json` 断言两跳条目（`art1173`、`medical`、`lostwage`）不再丢失、所有 `skipped` 标识都能回溯到中文原文，以及 CLI 输出与退出码契约。
