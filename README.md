# mincostflow

大规模有向图最小费用流（Successive Shortest Path + Johnson 势能重赋权 + 负环精确拦截与 128 位防溢出费用引擎，纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./mincostflow run <case.txt>
./mincostflow bench
```

> 注：`make` 在部分受限沙箱中需要可写的 `TMPDIR`，请确保 `TMPDIR` 指向有写权限的目录。

## 核心规范

1. **初始势能与正容量负费用环拦截**：
   - 支持包含合法负单价补贴边（无负环）、平行重边、零容量边与自环的有向图；
   - 求解前必须校验全图正容量边是否存在总费用严格小于零的闭合负环：若存在，立即返回 `{"op":"solve","ok":false,"error":"NEGATIVE_CYCLE"}`，绝不陷入死循环；
   - 无负环时基于全图初始势能将全部正残量边重赋权为非负，随后逐轮采用二叉堆 Dijkstra 寻找最小费用增广路并动态更新势能，确保大规模稀疏图高效收敛。
2. **精确限额流量、128 位费用防溢出与流守恒**：
   - 支持指定流量上限 `flow_limit`（`-1` 表示推送至全局最大可达流；`>= 0` 表示精确推送不超过 `flow_limit` 的最大可能流量）；
   - 流量采用 64 位有符号整数，总费用采用 128 位有符号整数精确累加，绝不发生 32/64 位回绕；
   - 支持 `UPDATE_EDGE` 动态修改边容量与费用并多次独立求解（每次 `SOLVE` 基于当前图容量快照独立从零推流，不污染原始边容量）。
3. **严格输入校验**：
   - 节点数 `<= 0`、端点越界、负容量、未知指令或参数缺失退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `GRAPH <n> <m>`，随后 `m` 行 `<u> <v> <cap> <cost>`（`0 <= u, v < n`，`cap >= 0`，`cost` 为 64 位有符号整数，按出现顺序编号 `0..m-1`）；
- `UPDATE_EDGE <idx> <new_cap> <new_cost>`：更新第 `idx` 条边的容量与单位费用，输出 `{"op":"update_edge","ok":true,"idx":I}`；
- `SOLVE <src> <sink> <flow_limit>`（`flow_limit == -1` 表示最大流）：输出 `{"op":"solve","ok":true,"flow":F,"cost":C,"augmentations":K,"conserved":true}` 或 `{"op":"solve","ok":false,"error":"NEGATIVE_CYCLE"}`。

## 性能门槛

- `./mincostflow bench`：5,000 节点、25,000 条含负费率补贴通道与平行链路的有向骨干图最小费用流压测，输出 `{"ok":..,"nodes":5000,"edges":25000,"flow":..,"cost":..,"conserved":true,"optimal":true,"seconds":..,"rss_mib":..}`，须达成 `ok == true`、`nodes >= 5000`、`edges >= 25000`、`conserved == true`、`optimal == true`、`seconds <= 0.55`、峰值 RSS `<= 48 MiB`；
  - `conserved`：按原始边反推流量后逐点校验基尔霍夫守恒；
  - `optimal`：对最终残量图做全图负环检测（环权与势能无关，不受不可达点陈旧势能影响），无负环即当前流量为最小费用流。
- `make test` 与 `make asan` 全部零错误、零告警通过（ASAN/UBSAN 版因插桩开销只做正确性与内存安全校验，性能门槛以 release 版为准）。

## 实现要点

- 初始势能由超级源 SPFA 一次算出，同时以“最短路径松弛边数达到 n”这一严格判据识别负环，存在即立刻报错，绝不循环；
- 每个势能阶段在零缩减成本残量图上求阻塞流（Dinic 层图 + 迭代式增广，避免深路径递归爆栈），单次 Dijkstra 可推送多条同费用路径，显著减少增广轮数；
- 残量弧按 `2i / 2i+1` 配对存放于扁平数组，构造与遍历均为均摊 O(1)，无逐边独立对象开销。
