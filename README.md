# linkcut

动态森林路径区间聚合（Link-Cut Tree）与在线动态最小生成森林引擎（C++17）。

## 核心语义与不变量

引擎提供两套确定性指令集（节点编号均为 `1..n`，权值均为 64 位有符号整数 `int64_t`）：
1. **动态森林路径聚合**：
   - `INIT <n>`：初始化 `n` 个孤立点（初始点权 `0`）
   - `SET_VAL <u> <w>`：将单点 `u` 的权值设为 `w`
   - `LINK <u> <v>`：若 `u != v` 且当前不连通，连入无向边 `(u, v)` 并输出 `ok: true`；否则保持图不变并输出 `ok: false`
   - `CUT <u> <v>`：仅当 `(u, v)` 是当前森林中的**直接边**时断开并输出 `ok: true`；若不连通或仅通过其他节点间接连通，保持图不变并输出 `ok: false`
   - `CONNECTED <u> <v>`：判定 `u` 与 `v` 是否连通
   - `PATH_ADD <u> <v> <delta>`：若连通，将 `u..v` 唯一简单路径上全部节点权值加 `delta` 并输出 `ok: true`；不连通输出 `ok: false`
   - `PATH_SUM <u> <v>` / `PATH_MAX <u> <v>`：若连通，输出路径节点数 `len` 及 64 位精确路径和/路径最大值（全负权须返回真实最大负数）；不连通输出 `ok: false`
2. **在线动态最小生成森林（Dynamic MST）**：
   - `MST_INIT <n>`：初始化 `n` 个节点的空图（`components = n`, `mst_edges = 0`, `mst_weight = 0`）
   - `MST_ADD <eid> <u> <v> <w>`：在线加入一条带权无向边 `(u, v, w)`（`u != v`）；若连通不同分量直接纳入生成森林，若形成环则当且仅当 `w` 严格小于环上最大边权时替换最大边（输出 `accepted` 与 `replaced_eid`）
   - `MST_QUERY`：输出当前 `components`、`mst_edges`、`mst_weight`

## 命令入口与性能门槛

```bash
make all
make test
make asan
./linkcut run <ops.txt>
./linkcut bench
```

- `./linkcut bench`：50,000 节点 200,000 次动态森林断连/路径加/路径聚合 + 20,000 节点 80,000 条动态边在线 MST 与离线 Kruskal 精确核对，要求 `ok == true`、`mst_exact == true`、`invariant_errors == 0`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`。
