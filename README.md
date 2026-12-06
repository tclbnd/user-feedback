# crdttext

## CLI

`python3 -B crdttext_check.py <case.json> [case.json ...]`

读取 UTF-8，按参数顺序输出 JSON 数组。
退出码 `0` 为全有效，`1` 为有无效文件，`2` 为无参数。

## 输入

- `{name, replicas, ops, deliveries}`，名称非空。
- `replicas` 为无重复非空数组，名称匹配 `[a-z0-9]{1,16}`。
- 操作均有唯一 `id` 与 `type`，ID 为 `clock@replica`，时钟为正整数。
- `insert` 含 `after`（插入 ID 或 `null`）、`char`（Unicode 标量）。
- `delete` 含 `target`（插入 ID）。
- `mark` 含 `mark,value,start,end`。样式是 `bold/italic/link`，值分别为 `true/true/非空字符串`，均可用 `null`。
- 端点为 `{id,side}`（`before/after`）或 `null`（文首/末）。
- `deliveries` 将副本映射到操作 ID 数组，缺省为空。

## 输出

- `{file,name,valid,error,converged,replicas}`，`file` 为文件名。
- 有效时 `error:null`。无效时后两项为 `null`，缺名称用文件名主干。
- 按输入顺序给出副本 `{replica,text,spans,clock,pending}`。
- `spans` 为 `{text,marks}` 数组，`clock` 为回放时钟，`pending` 为待应用操作数。

## 错误码

`BAD_SCHEMA`、`BAD_ID`、`UNKNOWN_REPLICA`、`DUPLICATE_ID`、`UNKNOWN_OP`、`BAD_REF`、`CLOCK_ORDER`。
依据 [RGA](https://doi.org/10.1016/j.jpdc.2010.12.006) 与 [Peritext](https://www.inkandswitch.com/peritext/)。

## 回放语义

- **重投幂等**：同一 ID 在一批投递中重复出现只生效一次；重复的 `delete` 仅维持墓碑。
- **乱序缓冲**：操作的引用（`after`/`target`/mark 端点）尚未到达时先挂起，引用补齐后按依赖链自动补放；无法满足的操作计入 `pending`，`clock` 取已投递操作的最大时钟。
- **RGA 次序**：插入挂到 `after` 节点的子链表，兄弟按 `(clock, replica)` 降序排列，再先序遍历成文本。并发插入的位置由 ID 决定，与到达次序无关；删除保留墓碑，后续插入与样式区间不漂移。
- **Peritext 样式**：`before`/`after` 把端点锚定在字符左右边界，mark 在回放结束后对最终序列统一求值，空区间（含反转区间）不生效；同名样式按 `(clock, replica)` 大者覆盖，`value:null` 同样参与覆盖以撤销样式。
- **收敛判定**：比较各副本可见的 `text` 与 `spans`；投递集合相同即应收敛，仅在存在 `pending` 或缺失操作时可能不一致。
