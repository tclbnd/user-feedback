# bcp47x — BCP 47 语言标签解析规范化与 RFC 4647 匹配引擎

纯 Python 3.9+ 标准库实现，遵循 RFC 5646（Tags for Identifying Languages）与 RFC 4647（Matching of Language Tags）。

## 模块与 CLI 契约

`bcp47x` 包导出 `Bcp47Error`、`parse_tag`、`canonicalize_tag`、`basic_filter`、`extended_filter`、`lookup_tag`、`evaluate_case`。

```bash
python3 -B bcp47_check.py fixtures/basic_bcp47.json [more_cases.json ...]
```

- 按参数顺序向 stdout 输出 JSON 数组；无参数退出码 `2`，任一用例 Schema 不合法退出码 `1`，全部合法退出码 `0`。
- Schema 不合法的用例输出 `{"name": "...", "valid": false, "error": "<message>", "results": []}`。

## 输入 Schema

用例对象含 `name`（可选 `str`，默认取文件名主干）与 `operations`（`list[dict]`），每项 `op` 为：
- `parse`: `{"op": "parse", "tag": str}`（标签本身不合法不影响用例 Schema）。
- `basic_filter`: `{"op": "basic_filter", "ranges": [str], "tags": [str]}`（RFC 4647 §3.3.1）。
- `extended_filter`: `{"op": "extended_filter", "ranges": [str], "tags": [str]}`（RFC 4647 §3.3.2）。
- `lookup`: `{"op": "lookup", "ranges": [str], "tags": [str], "default": str|null}`（RFC 4647 §3.4，`default` 可省略，默认 `null`）。

以下情况属于 Schema 不合法：用例非字典、`operations` 非列表、未知 `op`、`tag` 非字符串、`ranges`/`tags` 非列表、过滤或查找中的语言范围语法非法、`tags` 中含非法 BCP 47 标签、非 `null` 的 `default` 非法。

## 规范要点

- `parse` 按 RFC 5646 §2.1 语法判定 `langtag` / `privateuse` / `grandfathered`（含 §2.2.8 全部 irregular 与 regular 条目），子标签大小写不敏感。
- `formatted` 按 RFC 5646 §2.1.1 大小写约定输出，扩展保持输入顺序；`canonical` 按 §4.5 把扩展按 singleton 升序排列，并把有 Preferred-Value 的 grandfathered 标签替换为注册表首选值。
- 过滤结果按 `ranges` 优先级顺序收集，去重时保留首次命中顺序与 `tags` 原始拼写；`lookup` 中的 `"*"` 跳过。
- `lookup` 的 `tried` 按尝试顺序记录每个不同的小写候选；全部未命中时 `matched` 取 `default` 且 `used_default: true`。

## 输出契约

- `parse`: `{"op": "parse", "valid_tag": bool, "kind": "langtag"|"privateuse"|"grandfathered"|null, "formatted": str|null, "canonical": str|null, "parts": dict|null, "error": str|null}`
- `parts`: `{"language": str|null, "extlangs": [str], "script": str|null, "region": str|null, "variants": [str], "extensions": {singleton: [str]}, "privateuse": str|null}`；`privateuse` 形如 `"x-abc"`，grandfathered 与纯 privateuse 标签的 `language` 为 `null`，标签不合法时 `parts` 为 `null`、`error` 为说明字符串。
- `basic_filter` / `extended_filter`: `{"op": "...", "matches": [str]}`
- `lookup`: `{"op": "lookup", "matched": str|null, "used_default": bool, "tried": [str]}`
- 用例：`{"name": str, "valid": true, "error": null, "results": [...]}`
