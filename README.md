# feednorm · 订阅源归一化

依据 RFC 4287（Atom 1.0）、RSS 2.0 规范、XML Base、RFC 3986 §5.2、RFC 3339 §5.6 与 RFC 822 §5。

## 命令行

```bash
python3 -B feednorm_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部合法退出 `0`，任一输入不可读或无效退出 `1`。

## 输入

- 顶层含 `name`（非空字符串）与非空数组 `sources`；每项含唯一非空字符串 `id`、绝对 URI `base`（文档地址）与字符串 `xml`。
- `xml` 根元素为 Atom 命名空间的 `feed`，或 `version="2.0"` 的 `rss`。
- 以下情况视为输入无效：XML 不合法，Atom 条目缺 `id` 或 `updated`，RSS 条目 `title` 与 `description` 都缺，文本构造 `type` 不在 `text`、`html`、`xhtml` 之内，时间不符合对应格式。

## 归一化

- 相对引用按 RFC 3986 §5.2 解析，基址为 `base` 经各层 `xml:base` 叠加后的结果，Atom 与 RSS 同样适用。
- 条目 `link`：Atom 取第一个 alternate 链接（RFC 4287 §4.2.7）；RSS 取 `link`，缺失时按 `guid` 的 `isPermaLink`（RSS 2.0 默认 `true`）决定，都没有则为 `null`。
- `id`：Atom 取 `atom:id`，RSS 取 `guid`，缺 `guid` 时取解析后的 `link`，均去首尾空白；仍无则为 `null`，不参与去重。
- `title`、`summary` 输出纯文本，空白折叠为单个空格并去首尾空白；Atom `summary` 为文本构造（RFC 4287 §3.1），RSS `description` 按 `html` 处理，缺失为 `null`。
- `published`、`updated` 统一为 UTC 的 `YYYY-MM-DDTHH:MM:SSZ`，舍去小数秒。RSS 两者都取 `pubDate`，两位年份按 RFC 2822 §4.3 补全，军用单字母时区按 RFC 1123 §5.2.14 视为 `+0000`。

## 去重与输出

- `id` 相同的条目只保留 `updated` 最晚的一条（`null` 视为最早），相同时保留输入中靠前的；丢弃条数记入 `duplicates`。
- `entries` 按 `updated` 降序，相同时按 `source` 在输入中的顺序、再按文档内顺序，`updated` 为 `null` 的排最后。条目字段为 `id`、`source`、`title`、`summary`、`link`、`published`、`updated`。
- `sources` 每项含 `id`、`format`（`atom` 或 `rss`）、`title`、`link`、`count`（去重前条目数）。
- 报告含 `file`、`name`、`valid`、`error`、`sources`、`entries`、`duplicates`；输入无效时 `error` 非空，后三项为 `null`。
