# coercetool — LLM Function Calling 参数容错强转与 Schema 纠偏器

纯 Python 3.9+ 标准库实现的 Agent Tool Calling 参数校验与容错强制转换引擎，支持严格/宽松双模式、字段别名冲突仲裁、枚举大小写唯一归一化、JSON 字符串二次解包与 `anyOf` 最小代价分支选择。

## CLI 契约

```bash
python3 -B coercetool_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "coerce", "mode": "coerce", "schema": {...}, "arguments": {...}}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表。
- 每个操作包含 `"op": "coerce"`、可选 `"mode"`（`"strict"` 或 `"coerce"`，默认 `"coerce"`）、`"schema"`（对象）与 `"arguments"`（任意 JSON 值）。

## 强转与校验规范

- **代价模型**：每次发生类型转换、JSON 字符串解包、字段别名映射或枚举大小写修正计 `1` 次强转代价（`coercions`）；默认值补齐不计代价。`mode: "strict"` 下不允许任何隐式强转（仅执行类型与约束校验及默认值补齐）。
- **基础类型（`coerce` 模式）**：
  - `integer`：严格 `int`（拒 `bool`）代价 `0`；整值有限 `float`（如 `5.0`，拒绝 `5.5`）或去空白后匹配 `^[+-]?\d+$` 的字符串代价 `1`；
  - `number`：有限 `int`/`float`（拒 `bool`）代价 `0`；合法有限十进制数值串（拒绝 `NaN`/`Infinity` 及下划线）代价 `1`；
  - `boolean`：`bool` 代价 `0`；去空白后大小写无关的 `"true"`/`"false"`/`"1"`/`"0"` 代价 `1`；
  - `null`：`null` 代价 `0`；去空白后大小写无关的 `"null"` 代价 `1`；
  - `string`：`str` 代价 `0`；有限标量 `int`/`float`/`bool` 可转为字符串（`bool` 输出 `"true"`/`"false"`）代价 `1`，拒绝将 `null`/`list`/`dict` 强转为字符串；
  - `array` / `object`：若实参为字符串，可尝试 JSON 解析为对应容器类型（代价 `+1`）后再递归处理内部项。
- **对象规则**：
  - 支持 `properties`、`required`、`additionalProperties`（布尔）、属性级 `default` 与 `aliases`（别名列表）；
  - 字段映射在 `coerce` 模式生效：若主字段与别名同时出现，或同一主字段的多个不同别名同时出现，报 `ALIAS_CONFLICT` 错误；缺失但声明 `default` 的属性自动补齐。
- **枚举与约束**：
  - 支持 `enum`、`minimum`、`maximum`、`minLength`、`maxLength`、`minItems`、`maxItems`（在转换后的值上校验）；
  - `enum` 精确匹配（严格类型）代价 `0`；`coerce` 模式下字符串值若仅大小写不同且恰好唯一匹配某枚举项则归一化（代价 `+1`），若存在多个大小写等价枚举项则报 `ENUM_AMBIGUOUS`。
- **`anyOf` 分支选择**：遍历所有分支，选取合法且总 `coercions` 最小的分支（平局取声明序最前者）；若均不合法则报 `ANYOF_FAILED`。

## 输出契约

每个操作返回：
```json
{
  "op": "coerce",
  "ok": true,
  "coercions": 2,
  "value": {...},
  "errors": [{"path": "/count", "code": "TYPE_ERROR"}]
}
```
- `ok: false` 时 `value` 为 `null`、`coercions` 为 `0`；`errors` 中 `path` 为 RFC 6901 JSON Pointer（根为 `""`），按 `(path, code)` 去重升序排列。
