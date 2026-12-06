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
