# json5doc

## CLI

`python3 json5doc_check.py <fixture.json>`
`--json` 可放在路径前后，输出相同。
文件为 UTF-8 编码的 JSON5 文本。

## Output

成功退出 0，stdout 为一个 JSON 对象。
`value` 为规范化后的文档，可为任意根值。
`stats.keys` 累计所有对象成员。
`stats.values` 计所有源值节点，包含根与容器。
非有限数统一写成 `{"$number":"NaN"}`、`{"$number":"Infinity"}` 或 `{"$number":"-Infinity"}`。
`warnings` 按出现顺序记录 `RAW_SEPARATOR`。

文档失败退出 1，输出 `{"error":{"code":…,"line":…,"column":…}}`。
错误和警告的位置按 Unicode 字符计，从 1 开始，CRLF 算一次换行。
读取失败定位在 (1, 1)。
命令用法错误退出 2，由 argparse 输出。

## 错误码

`BAD_FIXTURE` 无法读取或解码。`UNCLOSED_COMMENT` 注释未闭合。
`UNCLOSED_STRING` 字符串未闭合。`BAD_ESCAPE` 字符串转义无效。
`BAD_KEY` 成员名无效。`DUPLICATE_KEY` 同一对象内键名重复。
`BAD_NUMBER` 数值词法错误。`EXPECTED_VALUE` 缺少合法值。
`EXPECTED_COLON` 缺冒号。`EXPECTED_DELIMITER` 缺逗号或闭合符号。
`TRAILING_DATA` 根值结束后有其他内容。

语法依据 [JSON5 Specification 1.0.0](https://spec.json5.org/)。
