# winframe · SQL 窗口求值

参考 ISO/IEC 9075-2:2011 的 `<window clause>` 与 `<window function>`，以及 PostgreSQL 16 §4.2.8 Window Function Calls、§7.5 Sorting Rows 和 §9.22 Window Functions。

## 命令行

```bash
python3 -B winframe_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 为按参数顺序排列的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件不可读、JSON 或 Schema 无效时退出 `1`。

## 输入

- 顶层含非空字符串 `name`、`rows` 对象列表、非空 `windows` 列表。行值是有限数值、字符串或 `null`，缺列按 `null`。
- 窗口的 `alias` 为唯一非空字符串。`func` 取 `ROW_NUMBER`、`RANK`、`DENSE_RANK`、`LAG`、`LEAD`、`SUM`、`AVG`、`COUNT`。
- `arg` 为列名字符串或 `null`（默认），LAG、LEAD、SUM、AVG 必填。LAG、LEAD 可指定 `offset`（非负整数，默认 1）及 `default`（行值类型，默认 `null`）。
- `partition_by: [str]` 与 `order_by: [object]` 默认 `[]`。排序项含 `column: str`、`direction`（`ASC` 默认或 `DESC`）、`nulls`（`FIRST`、`LAST` 或默认 `null`）。
- `frame` 默认 `null`，显式设置含 `mode`（`ROWS`、`RANGE`、`GROUPS`）、边界对象 `start`、`end` 与 `exclude`（`NO_OTHERS` 默认、`CURRENT_ROW`、`GROUP`、`TIES`）。
- 边界 `type` 为 `UNBOUNDED_PRECEDING`、`PRECEDING`、`CURRENT_ROW`、`FOLLOWING`、`UNBOUNDED_FOLLOWING`。仅 `PRECEDING`、`FOLLOWING` 带非负 `offset`，在 ROWS/GROUPS 中是整数，在 RANGE 中是数值。
- 帧的合法组合见 PostgreSQL §4.2.8。RANGE 带偏移量时只允许一个数值排序键。同一排序列的非空值类型须同为数值或同为字符串，SUM、AVG 只接受数值列。

## 求值与输出

- 分区与排序按 SQL 语义，字符串按 Unicode 码点，数值按十进制字面值比较，排序键相等时保留输入顺序。默认 NULL 位置、帧类型、帧缺省与排除规则见 PostgreSQL 16 对应章节。
- SUM、AVG 忽略 NULL，空值集返回 `null`。仅整数值的 SUM 输出整数，其余 SUM 和 AVG 用精确十进制算术，并按 `ROUND_HALF_UP` 分别保留 6 位、4 位小数后输出 JSON 数值。COUNT 在 `arg: null` 时计帧内行数，否则计非空值。
- 报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`row_count: int|null`、`results: array|null`。输入无效时 `error` 为错误说明，后两项为 `null`。
- `row_count` 为输入行数。`results` 按 `windows` 顺序，每项为 `{alias: str, func: str, values: array}`，`values[i]` 对应 `rows[i]`。
