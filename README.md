# icumsg · 消息预览

## CLI

```bash
python3 -B icumsg_check.py [--json] <fixture.json>
```
Python 3.9+。读取 UTF-8，输出一个 JSON 对象。`--json` 与默认输出相同。
退出 `0` 表示回放完成，项内错误计入结果。夹具无效退出 `1`，用法错误退出 `2`。

## 输入 Schema

- 文件包含非空数组 `cases` 和可选字符串 `locale`，默认 `en`。
- 每项包含 `id, pattern, args`，可用字符串 `locale` 覆盖文件设置。
- `id` 为文件内唯一的非空字符串。`pattern` 为消息模板字符串。
- `args` 为对象或位置参数数组。键、值与数组下标按 JSON 表示。
- 插值接受字符串、数字、布尔值和 null。字符串选择使用字符串，复数选择使用数字。
- 支持简单插值和 `plural`、`selectordinal`、`select`。数值按 locale 输出十进制文本。

## Locale

`en`、`zh`、`ru`、`ar`、`pl`、`fr`，大小写无关，带地区等后缀时使用语言代码。

## 输出 Schema

- 回放为 `{results:[...]}`，顺序与输入相同。
- 成功项为 `{id,ok:true,result}`，结果是文本。失败项为 `{id,ok:false,error}`。
- 文件错误为 `{"error":"INVALID_FIXTURE"}`。

## 错误码

`SYNTAX_ERROR`、`UNCLOSED_BRACE`、`MISSING_OTHER`、`DUPLICATE_SELECTOR`、
`INVALID_OFFSET`、`MISSING_ARGUMENT`、`INVALID_ARGUMENT`、`UNSUPPORTED_LOCALE`、`DEPTH_LIMIT`。

[ICU MessageFormat](https://unicode-org.github.io/icu/userguide/format_parse/messages/) · [CLDR 49](https://www.unicode.org/cldr/charts/49/supplemental/language_plural_rules.html)
