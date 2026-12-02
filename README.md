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

- `Bind.params` 与 `DataRow.columns` 每项采用统一对象 `{"format": "text"|"binary", "is_null": bool, "value": str|null, "value_hex": str|null}`：`text` 列填充 `value`，`binary` 列填充 `value_hex`，SQL NULL 则 `is_null` 为 `true`（与空串严格区分）。
- `BackendKeyData` 与 `CancelRequest` 均输出整数 `pid` 与小写十六进制 `secret_key_hex`。
- `summary.query_count` 统计前端简单查询与扩展执行的次数；`summary.error_codes` 按序收集错误响应的 `C` 字段。
- 解析失败时 `valid` 为 `false`、`error` 为非空说明、`messages` 为空数组。

## 协议覆盖范围

- **启动与加密协商**：`SSLRequest` / `GSSENCRequest`（含后端单字节 `S`/`N`/`G` 应答，输出 `SSLResponse` / `GSSENCResponse`）、`CancelRequest`、`StartupMessage`。
- **认证**：`AuthenticationOk`、`AuthenticationKerberosV5`、`AuthenticationCleartextPassword`、`AuthenticationMD5Password`、`AuthenticationSCMCredential`、`AuthenticationGSS(Continue)`、`AuthenticationSSPI`、`AuthenticationSASL(Continue/Final)`，以及前端的 `PasswordMessage`、`SASLInitialResponse`、`SASLResponse`、`GSSResponse`（依据认证状态机判定 `p` 帧语义）。
- **扩展查询管道**：`Parse`/`Bind`/`Describe`/`Execute`/`Close`/`Sync`/`Flush` 与 `ParseComplete`/`BindComplete`/`CloseComplete`/`ParameterDescription`/`NoData`/`PortalSuspended`，格式码按协议广播规则展开。
- **结果集与通知**：`RowDescription`、`DataRow`、`CommandComplete`、`EmptyQueryResponse`、`ParameterStatus`、`BackendKeyData`、`ReadyForQuery`、`NotificationResponse`、`ErrorResponse`/`NoticeResponse`（字段级拆解为 `fields` 字典）。
- **COPY 与杂项**：`CopyIn/Out/BothResponse`、`CopyData`、`CopyDone`、`CopyFail`、`FunctionCall(Response)`、`NegotiateProtocolVersion`。
- **帧边界拦截**：截断的帧头/帧体、非法长度字（`<4` 或超过 1 GiB）、帧内尾随字节、未终止字符串、非法格式码与事务状态、未知消息类型均判定为 `ProtocolError`。

## 测试

```bash
python3 -B -m unittest discover -s tests -v
```
