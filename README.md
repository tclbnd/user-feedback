# mongoq · 商品文档查询与投影求值

依据 MongoDB Manual「Query and Projection Operators」「Query on Embedded/Nested Documents」「Query an Array」「Query an Array of Embedded Documents」「Project Fields to Return from Query」。

## 命令行

```bash
python3 -B mongoq_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组（对象键按码点升序），无参数退出 `2`，均合法退出 `0`，任一输入不可读、JSON 或结构无效退出 `1`。

## 输入

- 顶层含非空字符串 `name`、文档数组 `docs` 与查询数组 `queries`（均可空）。
- 文档为对象，含唯一非空字符串 `_id`。
- 查询含唯一非空字符串 `id`、对象 `filter` 与可选对象 `projection`（缺省或 `{}` 返回整篇文档）。

## 查询

- 顶层逻辑算子 `$and`、`$or`、`$nor` 取非空对象数组。字段算子为 `$eq`、`$ne`、`$gt`、`$gte`、`$lt`、`$lte`、`$in`、`$nin`、`$exists`、`$size`、`$all`、`$elemMatch`、`$not`。
- 字段名为点号路径，数字段作用于数组时按下标取元素。字段值对象的键全以 `$` 开头时是算子表达式，部分以 `$` 开头报 `BAD_OPERAND`，否则按值相等。
- 数值不区分整数与浮点，整数指小数部分为 0 的数，布尔不是数。比较算子只接受数或字符串，`$in`、`$nin`、`$all` 取数组，`$exists` 取布尔，`$size` 取非负整数，`$elemMatch` 与 `$not` 取非空对象。

## 投影

- 值为布尔或数（`0` 与 `false` 为排除，其余为包含），或仅用于顶层字段的 `{"$elemMatch": 条件}`。
- 包含模式默认带 `_id`；路径上已有的嵌入文档即使投影后为空也保留。

## 输出与错误码

- 报告含 `file`、`name`、`valid`、`error`、`results`，输入无效时 `error` 非空、`results` 为 `null`。
- `results` 与 `queries` 同序，每项含 `id`、`ok`、`code`、`matched`（命中文档的 `_id` 列表，按 `docs` 原序）与 `docs`（投影后的文档列表，同序）；失败时 `ok` 为 `false`、`code` 非空、后两项为 `null`。
- `code` 取 `UNKNOWN_OPERATOR`、`BAD_OPERAND`、`BAD_PROJECTION`、`PROJECTION_MIX`、`PATH_COLLISION`。先整体检查 `filter` 再检查 `projection`，投影错误按后三者顺序取第一个。
