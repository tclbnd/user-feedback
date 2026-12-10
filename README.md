# rtreeknn

高重叠动态二维空间索引（R\*-风格 R-Tree：最小面积扩张子树选择、双轴多切分点的重叠/面积最优分裂、删除下溢节点收缩与对象重插压缩、孤根回收、变异后逐层重算并收缩包围盒，以及带 `(dist2,id)` 字典序下界与子树 `minId` 同距剪枝的分支限界最优优先队列精确 K-NN）引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./rtreeknn run <case.txt>
./rtreeknn bench
```

## 几何语义与排序契约

- 所有空间对象以唯一 64 位非负整数 `id` 和闭区间二维整坐标包围盒 `(minx, miny, maxx, maxy)`（`minx <= maxx && miny <= maxy`，点对象即 `minx == maxx && miny == maxy`）表示。
- **窗口相交（`RANGE`）**：对象包围盒与查询窗口 `(qx1, qy1, qx2, qy2)` 闭区间相交（含边或角接触），即 `minx <= qx2 && maxx >= qx1 && miny <= qy2 && maxy >= qy1`；结果按 `id` 严格升序返回。
- **精确 K 近邻（`KNN`）**：查询点 `(qx, qy)` 到对象矩形的精确欧氏距离平方 `dist2 = dx*dx + dy*dy`，其中 `dx = (qx < minx) ? (minx - qx) : ((qx > maxx) ? (qx - maxx) : 0)`，`dy` 同理（点落入矩形内部或边界时 `dist2 = 0`）。按 `(dist2 升序, id 升序)` 稳定输出前 `min(k, live_count)` 个对象，并如实报告本次查询实际访问的索引节点数 `nodes_visited`。

## 脚本协议（`case.txt`）

每行一条指令，忽略空行与 `#` 注释：

- `INSERT <id> <minx> <miny> <maxx> <maxy>`：插入新对象（若 `id` 已存在或 `minx > maxx` / `miny > maxy` 判非法退出码 `1`）；
- `DELETE <id>`：删除对象，输出 `{"op":"delete","id":ID,"found":true|false}`；
- `UPDATE <id> <minx> <miny> <maxx> <maxy>`：更新已有对象坐标，输出 `{"op":"update","id":ID,"found":true|false}`；
- `RANGE <qx1> <qy1> <qx2> <qy2>`：输出 `{"op":"range","count":C,"ids":[...],"nodes_visited":V}`；
- `KNN <qx> <qy> <k>`（`k >= 1`）：输出 `{"op":"knn","count":C,"items":[[id,dist2],...],"nodes_visited":V}`；
- `STATS`：输出 `{"op":"stats","size":N,"height":H,"nodes":M}`。

输入文件缺失、空脚本、重复插入已存在 `id`、包围盒反转或参数非法时退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./rtreeknn bench`：100,000 个聚集+热点+随机混合二维对象写入、10,000 次删除、10,000 次跨区域更新移动、2,000 次 `K=16` 精确近邻查询与 500 次窗口检索（含全集暴力真值抽样核验），须满足 `ok == true`、`exact_verified == true`、`avg_knn_nodes <= 120`、`seconds <= 0.50`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
