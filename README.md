# csssel

## CLI

`python3 csssel_check.py <fixture.json> [--json]`
Python 3.9+。输入为 UTF-8 JSON，标准输出为 JSON。
退出码 0 表示已执行查询，单条语法错误随结果返回。
退出码 1 表示输入文件错误，2 表示命令行参数错误。

## Input

顶层为 `{"dom": element, "selectors": ["..."]}`。
元素必填 `tag`、`id`（非空字符串，`id` 在树内唯一）。
可选 `classes` 为字符串数组，`attributes` 为字符串映射。
可选 `children` 按文档顺序列出元素、文本或注释。
文本可写成字符串或 `{"text":"…"}`，注释写成 `{"comment":"…"}`。
属性表优先，未显式提供时由 `id` 和 `classes` 补 `id` 和 `class`。
轻 DOM 无命名空间，标签、属性名和值默认区分大小写。
每项查询传入一个复合或复杂选择器，逻辑伪类内可使用列表。

## Output

`{"results":[{"selector":"p","ids":["n1"],"specificity":[0,0,1]}]}`
结果保留输入顺序。命中 ID 按文档前序排列，每个元素只出现一次。
查询错误项为 `{"selector":"...","error":"..."}`。
`SYNTAX` 表示语法不成立，`UNSUPPORTED` 表示伪类或伪元素不支持。
`BAD_NTH` 表示位置表达式有误，`NESTED_HAS` 表示非法嵌套。
文件、文档结构或查询字段错误返回 `{"error":"BAD_FIXTURE"}`。

## Standards

按 W3C Selectors Level 4 的 §4、§6、§13–16 解释上述查询。
词法依据 CSS Syntax Module Level 3 的 §4、§6。
