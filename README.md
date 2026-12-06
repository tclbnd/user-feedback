# wandindex

## 命令行

Python 3.9+，仅使用标准库。
运行 `python3 wandindex_check.py <fixture.json> [--json]`。
输入采用 UTF-8，标准输出为单个 JSON 对象。
退出码 0 表示批次已处理，1 表示文件或结构错误，2 表示参数错误。

## 输入

顶层含正整数 `block_size` 和按序执行的 `operations` 数组。
`upsert` 含非负整数 `doc_id`、`weights`，可选 `metadata`。
同编号写入替换整份文档，`delete` 按 `doc_id` 删除。
`query` 含 `weights`、正整数 `top_k`，可选 `filter`。
`weights` 为词项到非负有限数字的映射。
`metadata`、`filter` 为标量映射，过滤要求字段存在且相等，布尔不与数字等同。
`bounds` 含 `term`，读取该词当前的索引上界。

## 输出

顶层为 `{"results":[...],"error":null}`，每项含 `op` 与 `error`，成功时 `error` 为 null。
删除项另含 `deleted`，查询项另含 `hits`、`scored_docs`、`blocks_skipped`。
`hits` 项含 `doc_id` 和 `score`，过滤后按精确点积降序，平分按编号升序，含零分。
`scored_docs` 计实际完整评分的文档，`blocks_skipped` 每浅跳越过一个词项块尾计一次。
上界项含 `term_max_score` 和 `blocks`，块含 `first_doc`、`last_doc`、`block_max_score`。
按输入十进制精确计算，分数用半偶舍入的六位小数字符串，上界保留精度且至少六位小数。
批级错误为 `INVALID_FIXTURE` 或 `INVALID_BLOCK_SIZE`，此时 `results` 为空。
逐项错误为 `INVALID_OPERATION`、`INVALID_DOC_ID`、`INVALID_TOP_K`、`INVALID_WEIGHTS`、
`INVALID_WEIGHT`、`INVALID_METADATA`、`INVALID_FILTER` 或 `INVALID_TERM`。

## 依据

[Broder 等，WAND（2003）](https://doi.org/10.1145/956863.956944)
[Ding 与 Suel，Block-Max WAND（2011）](https://doi.org/10.1145/2009916.2010048)
