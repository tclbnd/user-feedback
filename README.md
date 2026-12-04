# fcgistream — FastCGI 1.0 二进制多路复用记录流重组与编码引擎

纯 Python 3.9+ 标准库实现的 FastCGI 1.0 协议记录流解析、多路复用重组与 Name-Value 编解码引擎，遵循 FastCGI 1.0 规范。

## CLI 契约

```bash
python3 -B fcgistream_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `parse_stream`: `{"op": "parse_stream", "hex": str}`。
- `encode_nv`: `{"op": "encode_nv", "pairs": [{"name": str, "value": str}]}`。

## 协议规范要求（FastCGI 1.0）

- **记录帧与多路复用**：8 字节定长头（`version==1`）、跳过 `paddingLength`、严格区分管理记录（`requestId==0`：`GET_VALUES`/`GET_VALUES_RESULT`/`UNKNOWN_TYPE`）与应用记录（`requestId!=0`：`BEGIN_REQUEST`/`ABORT_REQUEST`/`END_REQUEST`/`PARAMS`/`STDIN`/`STDOUT`/`STDERR`/`DATA`），按 `requestId` 独立重组交错流。
- **流边界与 Name-Value 编码**：同一 `requestId` 的分段 `PARAMS`/`STDIN`/`STDOUT`/`STDERR`/`DATA` 跨记录连续拼接，遇零长记录关闭对应流（关闭后再收报错）；Name-Value 遵循 §3.4 的 1 字节 / 4 字节（最高位 `0x80`）变长长度编码。
- **错误码**：`INVALID_HEX`、`TRUNCATED`、`INVALID_VERSION`、`INVALID_TYPE`、`INVALID_REQUEST_ID`、`INVALID_BODY_LENGTH`、`DUPLICATE_REQUEST`、`UNKNOWN_REQUEST`、`STREAM_ALREADY_CLOSED`、`INVALID_NV`。

## 输出契约

- `parse_stream`: `{"op": "parse_stream", "ok": bool, "error_code": str|None, "record_count": int, "management": [{"type": str, "values": dict}], "requests": [{"request_id": int, "role": str|None, "keep_conn": bool|None, "params": dict, "params_closed": bool, "stdin_hex": str, "stdin_closed": bool, "stdout_hex": str, "stdout_closed": bool, "aborted": bool, "end_request": dict|None}]}`
- `encode_nv`: `{"op": "encode_nv", "ok": bool, "error_code": str|None, "hex": str|None}`
