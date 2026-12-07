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
- 支持命名参数（`{name}`）与位置参数（`{0}`、`{1}`），二者可在同一模板的不同层使用。
- 支持可递归嵌套的 `plural`、`selectordinal` 和 `select`；选择分支内可以继续放置插值和选择结构。
- `plural`/`selectordinal` 支持 `offset: n`、显式值（如 `=1.5`）以及 CLDR 分类关键字（`zero/one/two/few/many/other`）。显式 `=value` 按原始参数值匹配；CLDR 分类与 `#` 使用减去 offset 后的值，`#` 会渲染为最近一层复数/序数的调整后数值；内层复数会遮蔽外层 `#` 上下文。
- 英文撇号按 MessageFormat 习惯处理：`''` 输出一个 `'`；`It's` 这类后接普通字母的撇号保持原样；`'{'`、`'}'` 以及 `'{...}'` 中的花括号按原样输出。
- 数字按 locale 做十进制分组和小数点处理；复数分类使用 CLDR 规则。

## Locale

`en`、`zh`、`ru`、`ar`、`pl`、`fr`，大小写无关，带地区等后缀时使用语言代码（例如 `en-US`、`ru-RU`、`zh-Hans`）。当前内置这些语言的 CLDR 基数/序数分类；`en` 使用完整序数规则，`fr` 有序数 `one`，其余受支持语言的序数分类为 `other`。

## 输出 Schema

- 回放为 `{results:[...]}`，顺序与输入相同。
- 成功项为 `{id,ok:true,result}`，结果是最终预览文本。
- 失败项为 `{id,ok:false,error}`，`error` 是下列稳定错误码之一，便于逐条复核和定位翻译稿问题。
- 文件错误为 `{"error":"INVALID_FIXTURE"}`，退出码为 `1`；命令行参数用法错误退出 `2`。

## 错误码

`SYNTAX_ERROR`（模板语法或选择器格式错误）、`UNCLOSED_BRACE`（花括号未闭合）、`MISSING_OTHER`（选择缺少 `other` 分支）、`DUPLICATE_SELECTOR`（同一选择中重复的选择键）、`INVALID_OFFSET`（offset 不是非负数字）、`MISSING_ARGUMENT`（参数对象/数组中找不到键或下标）、`INVALID_ARGUMENT`（参数类型不符合插值或选择要求）、`UNSUPPORTED_LOCALE`、`DEPTH_LIMIT`（嵌套超过安全深度）。

每个夹具项的错误只影响该条结果；其余通知仍会正常给出预览文本。

[ICU MessageFormat](https://unicode-org.github.io/icu/userguide/format_parse/messages/) · [CLDR 49](https://www.unicode.org/cldr/charts/49/supplemental/language_plural_rules.html)
