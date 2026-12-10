# polybool

二维任意多边形（含孔洞、多层嵌套、共线重叠与自相交边界）精确布尔并/交/差/对称差与点包含空间查询工具（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./polybool run <case.txt>
./polybool bench
```

## 输入协议（`case.txt`）

每行一条指令，忽略空行与 `#` 注释：

- `POLY <A|B> <num_rings>`：定义多边形 `A` 或 `B`（`num_rings >= 0`），紧跟 `<num_rings>` 个 `RING` 段；
- `RING <k>`：定义一个闭合顶点环（`k >= 3`），紧跟 `<k>` 行整数坐标 `x y`（范围 `-100000 <= x, y <= 100000`），首尾自动闭合。多边形内部严格采用 **奇偶（Even-Odd）填充规则**，不依赖输入环绕行方向，支持孔洞、多层嵌套（岛中湖/湖中岛）、相邻重复点、共线冗余点以及自相交环；
- `OP <UNION|INTERSECT|DIFF|XOR>`：对当前 `A` 与 `B` 执行精确布尔运算（须先定义 `A` 和 `B`），其中 `DIFF` 表示 `A \ B`。输出单行 JSON，并将结果缓存为当前结果集供后续 `QUERY` 查询；
- `QUERY <x> <y>`：在最近一次 `OP` 的精确结果上判定整数点 `(x, y)` 的位置归属（须先执行过 `OP`），输出 `{"op":"query","x":x,"y":y,"pos":"INSIDE|BOUNDARY|OUTSIDE"}`。

输入格式非法、坐标越界（`|x| > 100000` 或 `|y| > 100000`）、环顶点数 `< 3`、参数缺失/多余或未先定义即操作时，退出码为 `1` 并打印 `{"error":"INVALID"}`；命令行参数错误退出码为 `2`。

## 输出契约

每条 `OP` 输出单行 JSON，所有数值均基于精确有理数几何计算（零浮点舍入误差）：

- `op`：运算名称（`UNION`、`INTERSECT`、`DIFF`、`XOR`）；
- `area_num`、`area_den`：精确面积的最简分数字符串（分母恒正，空结果时为 `"0"` 和 `"1"`）；
- `outer_rings`：规范化输出外轮廓（逆时针 CCW）数量；两实心区域仅在单顶点接触时按内侧边界拆分，计为独立外轮廓；
- `hole_rings`：规范化输出内孔洞（顺时针 CW）数量；
- `total_vertices`：消除零面积毛刺并合并连续共线边后的所有规范化输出环顶点数之和；
- `bbox`：精确有理数包围盒 `[min_x_num, min_x_den, min_y_num, min_y_den, max_x_num, max_x_den, max_y_num, max_y_den]`（均为最简正分母分数字符串；空结果时为 `null`）。

## 性能与质量要求

- `./polybool bench`：确定性批量执行 120 组复杂带孔、斜交与锯齿多边形对的全部四种布尔运算（共 480 次精确求解），要求 `ok == true`、`ops == 480`、校验汇总哈希准确、`seconds <= 0.55`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
