# xpathdoc

## 命令行

Python 3.9+，仅使用标准库。
运行 `python3 xpathdoc_check.py <fixture.json> [--json]`。
输入采用 UTF-8，标准输出为单个 JSON 对象。
退出码 0 表示批次已处理，1 表示文件或结构错误，2 表示参数错误。

## 输入

顶层含 `tree`、`queries` 和可选的 `namespaces`。
`queries` 是表达式字符串数组，从文档根求值，变量绑定为空。
`namespaces` 将表达式前缀映射到命名空间 URI。
节点有 `type`，根为 `root`，含 `children` 数组及一个文档元素。
`element` 有本地名 `tag`，可选 `prefix`、`namespace_uri`。
元素可带局部命名空间映射 `namespaces`，空键表示默认命名空间。
元素的 `attributes`、`children` 数组缺省为空。
属性含 `name`、`value`，可选 `prefix`、`namespace_uri`、布尔 `is_id`。
`text`、`comment`、`processing-instruction` 含 `value`，处理指令还含 `target`。

## 输出

顶层为 `{"results":[...],"error":null}`，逐条对应输入查询。
成功项含 `type` 和 `value`，类型为 `nodeset`、`number`、`string`、`boolean`。
节点集为文档序去重路径。根是 `/`，如 `/0/1/@0` 表示属性，`/#前缀` 是命名空间后缀。
子序号和属性序号从 0 起算，连续文本归并，空文本省略。
非有限数用字符串 `NaN`、`Infinity`、`-Infinity`，保留有限数的符号零。
失败项仅含 `error`，取 `SYNTAX_ERROR`、`UNDEFINED_PREFIX`、`UNKNOWN_FUNCTION`、
`WRONG_ARITY`、`TYPE_ERROR` 或 `UNDEFINED_VARIABLE`。
文件或结构错误时 `results` 为空，`error` 为 `INVALID_FIXTURE`。

## 依据

[W3C XPath 1.0](https://www.w3.org/TR/1999/REC-xpath-19991116/)
