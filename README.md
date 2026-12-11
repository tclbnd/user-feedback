# edmonds — 零依赖一般无向图最大基数匹配与 Tutte–Berge 最优性证书引擎

## 概览

`edmonds` 是纯 C++17 实现的零外部依赖一般无向图最大基数匹配求解与独立验证引擎，基于 Edmonds 带花树（Blossom）交错森林收缩与 Gallai–Edmonds 奇集分解，输出全局最大匹配及可在线性时间内独立核验的 Tutte–Berge 最优性上界证书。

## 构建与运行

```bash
make all
./edmonds solve <graph.txt>
./edmonds verify <graph.txt> <cert.txt>
./edmonds bench
make test
make asan
```

## 图输入格式（`graph.txt`）

忽略空行与 `#` 注释行：
- 首条有效语句为 `GRAPH <n> <m>`，声明顶点数 `n`（`1 <= n <= 20000`，顶点编号 `0 .. n-1`）与边记录数 `m`（`0 <= m <= 200000`）；
- 其后恰有 `m` 条无向边语句 `E <u> <v>`（`0 <= u, v < n`）；自环（`u == v`）与重复无向边自动忽略；
- 文件缺失、头部缺失、边数与 `m` 不一致、顶点越界或存在非法语句时返回退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

## 命令协议与数学证书语义

### 1. `./edmonds solve <graph.txt>`

求解输入图的全局最大匹配 `M` 及 Tutte–Berge 奇集障碍 `S`（`S ⊆ V`），输出单行 JSON（退出码 `0`）：

```json
{"ok":true,"n":6,"matching_size":3,"edges":[[0,1],[2,3],[4,5]],"barrier":[],"odd_components":0,"certified":true}
```

- `edges`：所有匹配边 `[u, v]`（统一满足 `u < v`，且按 `(u, v)` 严格升序排列），每条边均存在于原图，任意两匹配边无公共顶点；
- `barrier`：按升序去重排列的顶点割集 `S`（`0 <= s < n`），构成全局最优性证书；
- `odd_components`：原图删去 `barrier` 中全部顶点（及关联边）后，剩余诱导子图中**顶点数为奇数的连通分量个数** `odd(G - S)`；
- **Tutte–Berge 紧等式**：必须严格满足 `2 * matching_size == n + len(barrier) - odd_components`，且 `certified == true`。

### 2. `./edmonds verify <graph.txt> <cert.txt>`

读取 `graph.txt` 与证书文本文件 `cert.txt`，独立核查匹配合法性与 Tutte–Berge 最优性等式。`cert.txt` 支持两种等价格式之一：
- 直接传入 `./edmonds solve` 输出的单行 JSON；或
- 文本行协议（忽略空行和 `#` 注释）：`MATCH <u> <v>` 与 `BARRIER <v>`。

校验全部通过返回退出码 `0` 并输出：
```json
{"ok":true,"valid":true,"matching_size":3,"barrier_size":0,"odd_components":0}
```
若图或证书语法非法、或匹配含不存在边/自环/顶点重复、或 `barrier` 含越界/重复顶点、或 `2 * matching_size != n + barrier_size - odd_components`，返回退出码 `1` 并输出 `{"ok":true,"valid":false,"reason":"..."}`（输入文件缺失或语法彻底非法输出 `{"ok":false,"error":"INVALID"}`）。

## 基准命令 `./edmonds bench`

内置 `40` 张多样化一般无向图（覆盖多级嵌套奇环、Petersen 变体、桥接奇环链、非二分稀疏与稠密随机图，累计顶点数 `>= 18,000`、总边数 `>= 60,000`），对每张图求解最大匹配并独立运行 $O(V+E)$ 校验器逐张核验匹配合法性与 Tutte–Berge 紧等式，输出单行 JSON：

```json
{"ok":true,"graphs":40,"total_vertices":19200,"total_edges":72000,"total_matching":8900,"all_certified":true,"seconds":0.085000,"peak_rss_bytes":16777216}
```

验收指标：`ok == true`、`graphs == 40`、`total_vertices >= 18000`、`total_edges >= 60000`、`all_certified == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
