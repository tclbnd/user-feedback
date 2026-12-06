# mustachex

## CLI

`python3 -B mustachex_check.py <fixture.json> [--json]`

使用 Python 3.9+ 标准库，读取 UTF-8，默认和 `--json` 均输出一个 JSON 对象。
退出码 `0` 为渲染成功，`1` 为输入或模板错误，`2` 为用法错误。

## 输入

- `template` 为模板字符串。
- `data` 为任意 JSON 值。
- `partials` 为可选的名称到模板字符串映射，缺省为空。
- `max_partial_depth` 为可选正整数，默认 `32`。

## 输出

- 成功为 `{"output": "..."}`。
- 失败为 `{"error": "错误码"}`。
- 空值插值为空串。其余非字符串用紧凑 JSON 表示。
- 区块判空采用 JSON 口径，零、空字符串、空数组、false 与 null 为假，空对象为真。
- HTML 转义为 `&amp;`、`&lt;`、`&gt;`、`&quot;`、`&#x27;`，对应 `& < > " '`。

## 错误码

- `BAD_FIXTURE`、`BAD_TAG`、`UNCLOSED_TAG`。
- `UNCLOSED_SECTION`、`SECTION_MISMATCH`、`BAD_DELIMITERS`、`PARTIAL_RECURSION`。

模板依据 [Mustache Specification v1.4.2](https://github.com/mustache/spec/releases/tag/v1.4.2) 的核心模块。
