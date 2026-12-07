# liquidtpl

`python3 liquidtpl_check.py [--json] <fixture.json>`
Python 3.9+，读取 UTF-8 JSON，stdout 输出一行 JSON。
带或不带 `--json` 的输出相同。
成功退出 0，处理失败退出 1，用法错误退出 2。

## 输入

`template` 为必填模板字符串。
`context` 为可选的 JSON 对象，默认 `{}`。
`max_iterations` 为整次渲染可访问的循环项数，默认 50。
预算为非负整数，嵌套循环计入同一预算。
夹具见 `fixtures/basic_liquidtpl.json` 与 `fixtures/storefront.json`。
标签含 `if/elsif/else`、`unless`、`case/when`、`for/break/continue`，
以及 `assign/capture/increment/decrement/cycle/raw/comment`。
过滤器含 `upcase/downcase/strip/lstrip/rstrip/replace/split/join/size/first/last/default`，
以及 `plus/minus/times/divided_by/modulo/round/sort/uniq/map/where`。

## 输出

成功时返回 `{"rendered":"…"}`，保留渲染结果的换行和空格。
错误时返回 `{"error":{"code":"…"}}`。

- `BAD_FIXTURE` 文件、JSON 或输入字段错误。
- `UNCLOSED_TAG` 插值、标签或块缺少结尾。
- `UNKNOWN_TAG` 子集未定义的标签。
- `UNKNOWN_FILTER` 子集未定义的过滤器。
- `SYNTAX_ERROR` 表达式或标签结构非法。
- `LOOP_LIMIT` 超出渲染循环预算。
- `RENDER_ERROR` 求值失败，如除数为零。

模板语义依据 [Shopify Liquid](https://shopify.dev/docs/api/liquid)。
