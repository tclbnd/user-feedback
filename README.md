# hnswidx — HNSW 分层导航小世界图近邻检索与软删除索引引擎

纯 Python 3.9+ 标准库实现的 HNSW（Hierarchical Navigable Small World，Malkov & Yashunin 2018）向量近邻检索索引，支持确定性层级插入、L2/余弦距离、`simple` 与 `heuristic` 选邻裁剪及保持图连通性的软删除。

## CLI 契约

```bash
python3 -B hnswidx_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`dim`（正严格整数）、`metric`（`"l2"` | `"cosine"`）、`m`（正严格整数，高层最大度；第 0 层为 `2*m`）、`ef_construction`（正严格整数）、可选 `select_mode`（`"simple"` | `"heuristic"`，默认 `"heuristic"`）、可选 `keep_pruned`（默认 `true`）与非空 `operations` 列表：
  - `insert`：`node_id`（非空字符串）、`vector`（长度 `dim` 有限浮点列表）、`level`（非负严格整数）；
  - `delete`：`node_id`（非空字符串，软删除）；
  - `search`：`query`（长度 `dim` 有限浮点列表）、`k`（正严格整数）、`ef_search`（正严格整数）；
  - `inspect`：返回当前图结构摘要。

## HNSW 算法规范（Malkov & Yashunin 2018）

- **距离度量**：`l2` 为欧氏距离；`cosine` 为 `1 - cos_sim`（任一零向量距离取 `1.0`）。维度不符报 `DIM_MISMATCH`，重复插入报 `NODE_EXISTS`。
- **分层插入（Algorithm 1–4）**：按论文流程从 `max_level` 经 `ef=1` 下降至 `level + 1`，再于 `min(level, max_level)..0` 层执行 `SEARCH-LAYER(ef_construction)`、按 `select_mode` 选邻建双向边并对超度邻居裁剪（第 0 层上限 `2*m`，高层上限 `m`）；若 `level > max_level` 更新入口点。所有距离平分均按 `node_id` 字典序升序决胜。
- **软删除与检索（Algorithm 5）**：`delete` 标记节点为墓碑且保留其图边以维持导航连通性（不存在或已删返回 `deleted: false`）。`search` 从入口点逐层 `ef=1` 下降至第 0 层后，执行扩展检索收集至多 `max(ef_search, k)` 个**未删除**最近邻候选（遍历期间仍穿过墓碑节点探索其邻居），最终返回前 `k` 个未删除结果。所有输出浮点保留 `6` 位小数。

## 输出契约

- `insert`：`{"op": "insert", "ok": bool, "error_code": str|null, "node_id": str, "level": int|null, "entry_point": str|null, "max_level": int}`
- `delete`：`{"op": "delete", "ok": true, "error_code": null, "node_id": str, "deleted": bool}`
- `search`：`{"op": "search", "ok": bool, "error_code": str|null, "hits": [{"node_id": str, "distance": float}]|null}`
- `inspect`：`{"op": "inspect", "ok": true, "error_code": null, "entry_point": str|null, "max_level": int, "active_count": int, "deleted_count": int, "layers": {str(level): {node_id: [neighbor_ids]}}}`
