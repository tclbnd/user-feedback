# hippoppr · 图谱多跳记忆检索

依据 *HippoRAG*（Gutierrez 等，NeurIPS 2024）做 Personalized PageRank 段落检索。

`python3 -B hippoppr_check.py [--json] <fixture.json>`

缺参数退出 2，成功 0，出错 1 并输出 `{"error": CODE}`。

错误码 `INVALID_FIXTURE`、`INVALID_OPTION`、`INVALID_DAMPING`（0<d<1）、`NEGATIVE_WEIGHT`、`UNKNOWN_NODE`、`DUPLICATE_NODE`、`EMPTY_SEEDS`。

## 输入

- 必填 `name, entities, passages, query`，可选 `triples, synonyms, options`，未知字段拒绝；权重为非负数。
- `passages` 为 `{doc_id: {entity: 次数}}`，`triples` 为 `[主,关系,宾,权重?]`，`synonyms` 为 `[实体,实体,相似度]`。
- `query`: `{seeds: {entity: 权重}, priors?: {doc_id: 权重}}`。
- `options` 默认 `damping 0.5,tol 1e-9,max_iter 100,top_k 5,passage_weight_factor 0.05,synonym_threshold 0.8,directed false,exclude_docs []`。

## 口径

- 实体与段落按次数连双向边；三元组默认权重 1，按 `directed` 定向；同义词达阈值连双向边。
- 节点对边权为其间全部关系总强度，无自环与零权边。
- `exclude_docs` 段落建图前移除，先验忽略。
- `p` 为种子分布与先验分布混合，先验占比 `passage_weight_factor`。
- 从 `r0=p` 迭代，`sum(r)` 恒为 1，任何重启只落在 `p` 上；L1 残差 `<tol` 即停，否则 `converged=false`。

## 输出

含 `name, error, nodes, converged, iterations`；`edges` 计正权有向边，`dangling` 列无出边节点（升序）；`seeds` 列 `p` 正分量 `{id, weight}`，`results` 取前 `top_k` 段落 `{rank, doc_id, score}`，均按 6 位舍入降序、同值 id 升序。
