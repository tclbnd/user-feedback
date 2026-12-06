# openapiro · OpenAPI 3.1 路由、参数样式与内容协商

依据 OpenAPI 3.1.1 §4.8.8、§4.8.9、§4.8.12（Style Values、Style Examples）、RFC 6570 §2.3 与 RFC 9110 §12.5.1。

## 命令行

```bash
python3 -B openapiro_check.py <input.json> [...]
python3 -B openapiro_check.py <input.json> -o evidence/<name>.report.json
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数退出 `2`，全部合法退出 `0`，文件、JSON 或结构错误退出 `1`。
`-o/--out FILE` 把同一份报告原样写入 `FILE`；报告仅依赖输入内容（字段顺序、数组顺序固定），重复运行逐字节一致，可直接 `diff` 作为回放证据。`evidence/` 下保留了两个 fixture 的基线报告，联调时用同一份描述重新生成并与基线比较即可定位差异。

## 输入

- 顶层 `{name, paths, requests, serialize: []}`，`name` 非空，`paths` 为非空 Paths Object。
- 路径以 `/` 开头，仅变量名不同的同形模板属非法输入。Path Item 级 `parameters` 按 `(name, in)` 由 Operation 级覆盖；合并后模板变量必须与必填 `path` 参数一一对应，否则整份描述判为结构错误（`valid=false`）。
- Parameter 的 `in` 取 `path`、`query`、`header`，`style`、`explode` 沿用规范默认值（`path/header` 默认 `simple`，`query` 默认 `form`；`explode` 默认随 `form` 为 `true`，其余为 `false`）。位置与样式的合法组合按 §4.8.12 表校验：`path` 支持 `simple/label/matrix`，`query` 支持 `form/spaceDelimited/pipeDelimited/deepObject`，`header` 仅 `simple`；`spaceDelimited/pipeDelimited` 限数组且 `explode=false`，`deepObject` 限对象且 `explode=true`。`schema.type` 取 `string`（缺省）、`integer`、`number`、`boolean`、`array`、`object`，`items`、`properties` 限基本类型。
- `requests[i]` 为 `{id, method, path, headers: {}}`，`id` 唯一，`path` 可带 `?query`；`serialize[i]` 含 `id, name, in, value`，可选 `style, explode`。

## 输出

- 报告 `{file, name, valid, error, requests, serialized}`，无效时后两项为 `null`。
- `requests[i]` 为 `{id, error, param, template, operation, params, response, media_type}`。`operation` 取 `operationId`，缺省为 `"<METHOD> <template>"`，`params` 以 `"<in>.<name>"` 为键，值按 `schema` 转型，省略缺席可选项。
- 路由按段匹配：字面段优先于变量段，多模板匹配时取字面段最多者，并列（不同模板且字面段数相同）记 `AMBIGUOUS_PATH`，无模板命中记 `NOT_FOUND`，模板命中但方法不存在记 `METHOD_NOT_ALLOWED`。
- 参数解析按声明的样式还原：`matrix`（`;name=…`、对象 explode 的 `;k=v`）、`label`（`.` 前缀）、`simple`（路径/头的逗号形式）、`form`（含对象 explode 时的同名分散键与数组重复键）、`spaceDelimited`/`pipeDelimited`（空格/竖线分隔）、`deepObject`（`name[key]=value` 括号键）。查询串百分号解码、保留字面 `+`；路径与头的值按对应样式解码。`integer/number/boolean` 转型失败（布尔仅接受 `true`/`false`）记 `PARAM_INVALID`，必填缺席记 `PARAM_MISSING`。
- `response` 取最小的 `200`–`299` 数字键；无数字键时取 `2XX`，再后备 `default` 或 `null`。无 `content` 时 `media_type` 为 `null`。
- 内容协商遵循 RFC 9110 §12.5.1：解析 Accept 的媒体范围与 `q` 值，先按范围具体度（精确 > `type/*` > `*/*`）取每个已声明类型的有效 q，再按 q 从高到低选择；`q=0` 视为不可接受，同 q 取先声明者，媒体类型比较忽略大小写。Accept 缺席或无有效范围时取首个声明的类型；全部范围都不可接受记 `NOT_ACCEPTABLE`。
- `error` 取 `NOT_FOUND`、`AMBIGUOUS_PATH`、`METHOD_NOT_ALLOWED`、`PARAM_MISSING`、`PARAM_INVALID`、`NOT_ACCEPTABLE` 或 `null`。出错时 `params`、`response`、`media_type` 为 `null`；`param` 仅在参数错误时为首个出错键（依 path、query、header，再按 `name` 码点）。
- `serialized[i]` 为 `{id, error, result}`，错误时 `result: null`。`error` 取 `STYLE_INVALID`（样式与位置或 `explode` 不符）、`VALUE_INVALID`（规范表为 n/a、嵌套结构、`null` 或含 `null` 元素）；`spaceDelimited`、`pipeDelimited` 带 `name=` 前缀，unreserved 以外的字符（含空格分隔符）一律百分号编码，样式自身的结构分隔符保持字面。生成的片段与回放端使用同一套样式规则，可直接放入请求的对应位置复核。
