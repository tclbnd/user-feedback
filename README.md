# mustachex

通知正文的 Mustache 预览渲染器，符合
[Mustache Specification v1.4.2](https://github.com/mustache/spec/releases/tag/v1.4.2)
的核心模块。模板、收件人数据与共用局部模板写在同一份 JSON 文件中，渲染只依赖
Python 3.9+ 标准库。

## CLI

`python3 -B mustachex_check.py <fixture.json> [--json]`

读取 UTF-8 编码的 JSON 文件，默认和 `--json` 均在标准输出打印一个 JSON 对象；
失败时标准错误另附一行可读诊断。退出码 `0` 为渲染成功，`1` 为输入或模板错误，
`2` 为用法错误。

## 输入

- `template` 为模板字符串（必填）。
- `data` 为任意 JSON 值（必填）。
- `partials` 为可选的名称到模板字符串映射，缺省为空；引用缺失的局部模板按空串渲染。
- `max_partial_depth` 为可选正整数，默认 `32`，用于限制局部模板展开深度。

## 输出

- 成功为 `{"output": "..."}`，模板的换行（含 `\r\n`）与缩进原样保留。
- 失败为 `{"error": "错误码"}`，stderr 同时给出带偏移量或标签名的说明。
- 空值插值为空串。其余非字符串用紧凑 JSON 表示（布尔为 `true`/`false`）。
- 区块判空采用 JSON 口径，零、空字符串、空数组、false 与 null 为假，空对象为真。
- HTML 转义为 `&amp;`、`&lt;`、`&gt;`、`&quot;`、`&#x27;`，对应 `& < > " '`；
  `{{{name}}}` 与 `{{&name}}` 不转义。

## 支持的核心语法

- 变量插值 `{{name}}`、不转义插值 `{{{name}}}` / `{{&name}}`，点号路径 `a.b.c`
  与隐式迭代器 `{{.}}`，1.4.2 的可选查找前缀 `{{~name}}`。
- 列表区块 `{{#list}}…{{/list}}`、真值区块、对象上下文切换与取反区块
  `{{^list}}…{{/list}}`。
- 注释 `{{! … }}`、局部模板 `{{>name}}`（独立成行时按行缩进逐行套用）、
  自定义分隔符 `{{=<< >>=}}`（作用域限于当前模板或局部模板）。
- 独立成行的标签会吞掉自身缩进与行尾换行；行内标签保留周围空白。

## 错误码

- `BAD_FIXTURE`：JSON 无法解析，或字段类型/取值不符合输入约定。
- `BAD_TAG`：标签为空、名称非法，或使用了核心模块之外的标签符号。
- `UNCLOSED_TAG`：遇到分隔符开头却找不到匹配的结束分隔符。
- `UNCLOSED_SECTION`：区块标签到模板结束仍未关闭。
- `SECTION_MISMATCH`：关闭标签没有匹配的开启区块，或名称不一致。
- `BAD_DELIMITERS`：自定义分隔符标签不是恰好两个非空白且不含 `=` 的记号。
- `PARTIAL_RECURSION`：局部模板展开超过 `max_partial_depth`。

