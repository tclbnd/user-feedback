# cssselect

文档模板服务的选择器引擎，Python 3.9+ 标准库。按选择器从文档树里挑出元素，并计算选择器优先级，供样式合并和内容抽取使用。
`python3 -B cssselect_check.py [--json] fixture.json`

## 夹具

`{"items": [...]}`，按 `op` 执行：

- `select`：`selector` 为选择器列表字符串，`document` 为文档树。
- `specificity`：`selector` 为选择器列表字符串。

文档树节点为 `{"tag": ..., "attrs": {...}, "children": [...]}`，`attrs` 和 `children` 可省略，`id`、`class` 都写在 `attrs` 里。按 HTML 文档处理：元素名和属性名不区分大小写，属性值默认区分大小写。

支持类型、通配、ID、类、属性选择器，四种组合器，以及 `:is() :where() :not() :nth-child() :nth-last-child() :first-child :last-child :only-child :root`，不支持伪元素。

## 输出

`{"results": [...]}`，失败项为 `{"error": "CODE"}`。

- `select`：`matches` 为命中元素的先序编号（根为 0），升序且不重复。
- `specificity`：每个复杂选择器一个 `[a, b, c]`，顺序与输入一致。

夹具不可读退出 1 并报 `INVALID_FIXTURE`，参数错误退出 2。
错误码 `BAD_INPUT INVALID_SELECTOR INVALID_DOCUMENT INVALID_ITEM`。

遵循 W3C Selectors Level 4。测试 `python3 -B -m unittest discover -s tests`。
