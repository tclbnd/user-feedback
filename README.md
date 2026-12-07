# fluentl10n

`python3 fluentl10n_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库。读 UTF-8 JSON，输出一行 JSON。
退出码为成功 0、夹具错误 1、用法错误 2。

## 输入

`resource` 是 FTL 1.0 源文本。
`queries` 按顺序提供若干 `{"id":"panel.title","vars":{}}`。
`id` 可查询消息值或属性。可省略 `vars`，值为字符串或数字。
`locale` 默认 `en`，基数复数规则数据见 `fixtures/cldr_cardinal.json`。
`use_isolating` 默认 false，用于混排双向文本。
本工具直接支持术语属性插值，日期与数字格式化函数超出范围。

## 输出

`diagnostics` 按资源顺序给出 `code`、`target`、`line`，行号从 1 起。
`SYNTAX` 对应坏条目，未知条目名以空串表示。
`DUPLICATE_ID` 对应重复条目，查询采用首次成功载入的条目。

`results` 与查询逐项对应，每项有 `id`、`value`、`errors`。
`errors` 按求值顺序给出对象 `{"code":"MISSING_REFERENCE","target":"x"}`。
查不到条目或属性用 `MISSING_REFERENCE`，无消息值用 `NO_VALUE`。
找不到消息变量用 `MISSING_VARIABLE`，引用成环用 `CYCLE`。
未注册函数用 `UNKNOWN_FUNCTION`，展开超限用 `PLACEABLE_LIMIT`。
格式化保留可得文本，未求值片段写作 `{target}`。
夹具错误输出 `{"error":{"code":"BAD_FIXTURE"}}`。

回放示例见 `fixtures/`。
