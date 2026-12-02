# pgwireproxy

`pgwireproxy` 是基于 Python 3.9 标准库的数据库协议代理帧解包与会话审计引擎，遵循 **PostgreSQL Frontend/Backend Wire Protocol v3.0** 官方规范。

## 目录结构

`pgwire_cli.py`（CLI 入口）、`pgwireproxy/__init__.py`、`pgwireproxy/protocol.py`（导出 `inspect_session`、`ProtocolError`）、`fixtures/`、`tests/test_pgwire.py`。

## 输入 JSON 格式

CLI 接受一个或多个会话抓包 JSON 文件，每个文件为一个对象：

```json
{
  "name": "basic_simple_query",
  "segments": [
    { "dir": "F", "hex": "0000002100030000..." },
    { "dir": "B", "hex": "520000000800000000..." }
  ]
}
```

- `name`（可选）：用例名，缺省取文件名（不含扩展名）。
- `segments`：按时间顺序排列的抓包片段数组；每项含方向 `dir`（`"F"` 表示前端到后端，`"B"` 表示后端到前端）与原始字节负载 `hex`（十六进制）或 `b64`（Base64），单个片段可包含一条或多条连续协议帧。

## CLI 与输出契约

```bash
python3 -B pgwire_cli.py fixtures/basic_simple_query.json [more.json ...]
```

向标准输出打印 JSON 数组（缺参数退出码 `2`，正常处理退出码 `0`），每个输入文件对应一项：

```json
[{
  "name": "basic_simple_query",
  "valid": true,
  "error": null,
  "summary": {
    "protocol_version": "3.0",
    "startup_params": { "user": "app", "database": "orders" },
    "ssl_requested": false,
    "cancel_request": null,
    "auth_methods": ["AuthenticationOk"],
    "backend_pid": 4201,
    "tx_status": "I",
    "query_count": 1,
    "error_codes": []
  },
  "messages": [
    { "dir": "F", "type": "StartupMessage", "version": "3.0", "params": { "user": "app", "database": "orders" } }
  ]
}]
```

- `Bind.params` 与 `DataRow.columns` 每项采用统一对象 `{"format": "text"|"binary", "is_null": bool, "value": str|null, "value_hex": str|null}`。
- `BackendKeyData` 与 `CancelRequest` 均输出整数 `pid` 与小写十六进制 `secret_key_hex`。
- `summary.query_count` 统计前端简单查询与扩展执行的次数；`summary.error_codes` 按序收集错误响应的 `C` 字段。
- 解析失败时 `valid` 为 `false`、`error` 为非空说明、`messages` 为空数组。
