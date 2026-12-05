# jtdcheck — RFC 8927 JSON Type Definition (JTD) Schema 与实例校验诊断引擎

纯 Python 3.9+ 标准库实现的 RFC 8927 JSON Type Definition (JTD) 元规范校验器与实例诊断引擎，支持全部八种标准形态、整型范围与 RFC 3339 时间戳校验、判别联合（`discriminator`）与结构化路径错误报告。

## CLI 契约

```bash
python3 -B jtdcheck_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）与非空 `operations` 列表，每项为 `check_schema` 或 `validate`：
  - `check_schema`：`schema`（待校验的 JTD Schema 对象）；
  - `validate`：`schema`（JTD Schema 对象）、`instance`（任意 JSON 值）。

## RFC 8927 规范依据

- **Schema 合法性（RFC 8927 Sec. 2.2）**：
  - 严格验证八种互斥形态（Empty、Ref、Type、Enum、Elements、Properties、Values、Discriminator）、根级 `definitions`、未知关键字、`nullable`、`metadata`、`properties`/`optionalProperties` 键集互斥以及 `discriminator` 与 `mapping` 的全部结构约束；不合法报 `INVALID_SCHEMA`。
- **实例校验（RFC 8927 Sec. 3.2–3.3）**：
  - 支持 12 种内建 `type`（`boolean`/`string`/`timestamp`/`float32`/`float64`/`int8`/`uint8`/`int16`/`uint16`/`int32`/`uint32`，遵循 RFC 8927 数值范围与 RFC 3339 时间戳规范）、`nullable`、`enum`、`elements`、`properties`/`optionalProperties`/`additionalProperties`、`values`、`discriminator` 及递归 `ref`（循环直接引用不发生栈溢出，报 `CYCLIC_REF`）。
  - 错误项按 RFC 8927 规范记录 `{"instance_path": [str], "schema_path": [str]}`（路径段均为字符串），按 `(instance_path, schema_path)` 字典序排序。

## 输出契约

- `check_schema`：`{"op": "check_schema", "ok": bool, "error_code": str|null}`
- `validate`：`{"op": "validate", "ok": bool, "error_code": str|null, "valid_instance": bool|null, "errors": [{"instance_path": [str], "schema_path": [str]}]|null}`
