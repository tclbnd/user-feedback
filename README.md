# openapiro · OpenAPI 3.1 路由、参数样式与内容协商

依据 OpenAPI 3.1.1 §4.8.8、§4.8.9、§4.8.12（Style Values、Style Examples）、RFC 6570 §2.3 与 RFC 9110 §12.5.1。

## 命令行

```bash
python3 -B openapiro_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数退出 `2`，全部合法退出 `0`，文件、JSON 或结构错误退出 `1`。

## 输入

- 顶层 `{name, paths, requests, serialize: []}`，`name` 非空，`paths` 为非空 Paths Object。
- 路径以 `/` 开头，仅变量名不同的同形模板属非法输入。Path Item 级 `parameters` 按 `(name, in)` 由 Operation 级覆盖。
- Parameter 的 `in` 取 `path`、`query`、`header`，`style`、`explode` 沿用规范默认值；`schema.type` 取 `string`（缺省）、`integer`、`number`、`boolean`、`array`、`object`，`items`、`properties` 限基本类型。模板变量与必填 `path` 参数一一对应。
- `requests[i]` 为 `{id, method, path, headers: {}}`，`id` 唯一，`path` 可带 `?query`；`serialize[i]` 含 `id, name, in, value`，可选 `style, explode`。

## 输出

- 报告 `{file, name, valid, error, requests, serialized}`，无效时后两项为 `null`。
- `requests[i]` 为 `{id, error, param, template, operation, params, response, media_type}`。`operation` 缺省为 `"<METHOD> <template>"`，`params` 以 `"<in>.<name>"` 为键，值按 `schema` 转型，省略缺席可选项。
- 多模板匹配时取字面段最多者，并列记 `AMBIGUOUS_PATH`。
- `response` 取最小的 `200`–`299` 或 `2XX` 键，后备 `default` 或 `null`；无 `content` 时 `media_type` 为 `null`。Accept 缺席或无有效范围时取首个声明的类型，同 q 取先声明者，媒体类型比较忽略大小写。
- `error` 取 `NOT_FOUND`、`AMBIGUOUS_PATH`、`METHOD_NOT_ALLOWED`、`PARAM_MISSING`、`PARAM_INVALID`、`NOT_ACCEPTABLE` 或 `null`。出错时 `params`、`response`、`media_type` 为 `null`；`param` 仅在参数错误时为首个出错键（依 path、query、header，再按 `name` 码点）。
- 查询串百分号解码，保留字面 `+`。
- `serialized[i]` 为 `{id, error, result}`，错误时 `result: null`。`error` 取 `STYLE_INVALID`（样式与位置或 `explode` 不符）、`VALUE_INVALID`（规范表为 n/a 或含嵌套、`null` 元素）；`spaceDelimited`、`pipeDelimited` 带 `name=` 前缀，unreserved 以外的字符一律百分号编码。
