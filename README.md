# toolcompat · 工具 Schema 兼容审计

依据 JSON Schema 2020-12 Core §4.2、§10.2.1、§10.3 与 Validation §6、§9.2，指针见 RFC 6901。

## 命令行

```bash
python3 -B toolcompat_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组，无参数退出 `2`，均合法退出 `0`，输入不可读、JSON 或 Schema 无效退出 `1`。

## 输入

- 顶层含 `name`（非空字符串）、`old_schema`、`new_schema` 与数组 `calls`（可空），Schema 根 `type` 为 `"object"`。
- Schema 限用 `type`、`properties`、`required`、`additionalProperties`、`enum`、`minimum`、`maximum`、`exclusiveMinimum`、`exclusiveMaximum`、`default`、`oneOf`、`anyOf`、`items`、`title`、`description`。
- `calls` 项含唯一非空字符串 `id` 与 JSON 值 `args`。

## 兼容性分级

- 逐位置对比，`path` 为 Schema 指针（根 `""`），缺省 `items` 按 `{}`，类型按可接受实例集比较。
- `BREAKING`：`REQUIRED_ADDED`、`ENUM_ADDED`、`ENUM_VALUE_REMOVED`、`RANGE_NARROWED`、`TYPE_NARROWED`、`TYPE_CHANGED`、`ADDITIONAL_CLOSED`、`COMPOSITION_CHANGED`（`oneOf`/`anyOf` 变化）。
- `COMPATIBLE`：`REQUIRED_REMOVED`、`ENUM_REMOVED`、`ENUM_VALUE_ADDED`、`RANGE_WIDENED`、`TYPE_WIDENED`、`ADDITIONAL_OPENED`、新增可选属性 `PROPERTY_ADDED`。
- 新增必填属性只记 `REQUIRED_ADDED`。`PROPERTY_REMOVED` 在新对象 `additionalProperties` 为 `false` 时为 `BREAKING`，否则 `COMPATIBLE`。上下界任一收窄记一条 `RANGE_NARROWED`，`default` 与注释不计。
- `changes` 项为 `{path, kind, level}`，按 `path`、`kind` 码点升序。`verdict` 取最高级别，无变化为 `IDENTICAL`。

## 调用校验与输出

- 按 `new_schema` 校验，错误码 `TYPE_MISMATCH`、`REQUIRED_MISSING`、`ADDITIONAL_PROPERTY`、`ENUM_MISMATCH`、`OUT_OF_RANGE`、`NO_ONEOF_MATCH`、`AMBIGUOUS_ONEOF`、`NO_ANYOF_MATCH`。
- `errors` 项为 `{path, code}`，`path` 为实例指针（缺失、多余属性指向成员），按 `path`、`code` 码点升序。类型不符只报 `TYPE_MISMATCH`。
- 通过后才填充 `default`，只进入调用方给的对象，补入值为独立副本、不再展开。
- 报告含 `file`、`name`、`valid`、`error`、`verdict`、`changes`、`calls`，输入无效时 `error` 非空、后三项为 `null`。`calls` 每项含 `id`、`ok`、`errors`、`args`（失败为 `null`）。
