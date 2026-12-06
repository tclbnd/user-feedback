# rdfturtle

## 命令行

Python 3.9+，仅使用标准库。
运行 `python3 rdfturtle_check.py <fixture.json> [--json]`。
输入为 UTF-8，标准输出为一个 JSON 对象。
退出码 `0` 表示已处理批次，文档可各自失败。
退出码 `1` 表示文件读取或批次结构失败，`2` 表示参数错误。

## 输入

顶层只含 `documents` 数组，可以为空。
每项含非空且不重复的字符串 `id` 和字符串 `source`。
可选字符串 `base` 是文档的初始绝对 IRI。
文档状态在每一项开始时重置。

## 输出

顶层为 `{"documents":[...],"error":null}`，报告保持输入顺序。
每份报告为 `{"id":"...","triples":[...],"diagnostics":[...]}`。
`triples` 是去重后按码点升序排列的 N-Triples 行，每行含句点。
空白节点在文档内按首次语法遇到的顺序编号，从 `_:b0` 起。
同名空白节点在同一文档中复用编号。
失败文档的 `triples` 为空，`diagnostics` 仅含首条诊断。
诊断含 `code`、`line`、`column`，行和字符列以 1 起算。
初始 `base` 无效时报告第 1 行第 1 列。成功时 `diagnostics` 为空。

诊断码为 `SYNTAX_ERROR`、`UNDEFINED_PREFIX`、`INVALID_IRI`、`INVALID_ESCAPE`。
文件或批次结构错误时 `documents` 为空，`error` 为 `INVALID_FIXTURE`。

## 依据

[W3C RDF 1.1 Turtle](https://www.w3.org/TR/turtle/)
[W3C RDF 1.1 N-Triples](https://www.w3.org/TR/n-triples/)
[RFC 3986](https://www.rfc-editor.org/rfc/rfc3986.html#section-5.2)
