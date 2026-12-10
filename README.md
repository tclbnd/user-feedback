# chroute — 道路网层次收缩动态最短路与路径展开引擎

`chroute` 是一个面向有向加权路网的高性能离线预处理 + 在线动态改权最短路检索命令行工具（C++17，无第三方依赖）。

## 构建与运行

```bash
make all      # 生成 ./chroute (-O2)
make bench    # 运行内置多区城市路网混合动态改权与查询基准
make asan     # 编译并运行 AddressSanitizer / UBSan 诊断
make clean
```

命令行接口：

```bash
./chroute run <ops_file>
./chroute bench
```

## 输入脚本指令格式

`ops_file` 按行解析，空行与 `#` 后的注释忽略，所有顶点编号为 `0 .. n-1`，边权均为 64 位非负整数（可为 `0`，多跳路径总和可超过 32 位整型上限，需使用 64 位有符号整数计算）。

- `INIT <n>`
  初始化 `n` 个节点的空有向图，并重置全部状态与查询统计。
- `ADD_EDGE <eid> <u> <v> <w>`
  添加编号为 `eid`（唯一非负整数）的有向边 `u -> v`，权重 `w >= 0`。允许同一有序点对 `(u, v)` 存在多条平行边，允许自环 `u == v`，允许零权边 `w == 0`。
- `BUILD`
  基于已添加的有向图构建层次收缩（Contraction Hierarchies）双向检索索引，输出一行：
  `BUILD nodes=<n> base_edges=<m> shortcuts=<sc>`
  其中 `<m>` 为当前注册的原始有向边条数，`<sc>` 为生成的快捷边（不含原始边）数量。
- `UPDATE <eid> <new_w>`
  将已注册原始边 `eid` 的权重修改为 `new_w >= 0`（可调大也可调小），保持索引与最新边权完全一致（包括平行边最小权切换、旧快捷边失效回退与新快捷边生效），输出一行：
  `UPDATE eid=<eid> w=<new_w>`
- `QUERY <s> <t>`
  查询从 `s` 到 `t` 的最短有向距离，输出一行：
  - 可达：`DIST <s> <t> <dist>`（`s == t` 时 `<dist>` 为 `0`）
  - 不可达：`DIST <s> <t> INF`
- `PATH <s> <t>`
  查询最短有向距离并完整展开为**原始图顶点序列**（每一步相邻节点 `v_i -> v_{i+1}` 必须是当前图中存在的原始有向边，绝不能包含未经展开的快捷边直跳，且各跳当前最小原始边权之和严格等于 `<dist>`），输出一行：
  - 可达：`PATH <s> <t> <dist> <hops> <v0> <v1> ... <vk>`（`<hops>` 为顶点数 `k+1`；`s == t` 时输出 `PATH <s> <s> 0 1 <s>`）
  - 不可达：`PATH <s> <t> INF 0`
- `STATS`
  输出自最近一次 `INIT` 以来累计 `QUERY` + `PATH` 的总次数、累计 `UPDATE` 次数，以及单次查询平均结算（弹出扩展）的节点数（保留 2 位小数）：
  `STATS queries=<q> updates=<u> avg_settled=<val>`

## 内置压测输出约定

`./chroute bench` 构造确定性的 16,384 节点多片区有向城市路网（含跨区高架单向通道、立交匝道与平行辅路），执行一次 `BUILD`、60 次混合升降权 `UPDATE` 与 3,000 次 `QUERY`/`PATH` 混合检索，最终输出一行：

```text
BENCH nodes=<n> edges=<m> queries=<q> updates=<u> checksum=<u64> avg_settled=<val> elapsed_ms=<ms>
```

其中 `checksum` 按确定性哈希汇总全部查询结果的最短距离与展开路径合法性验证，要求与精确最短路完全一致，且 `avg_settled` 体现层次向上搜索剪枝效果（远小于全图规模）。
