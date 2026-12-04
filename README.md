# mqttwire — OASIS MQTT v3.1.1 / v5.0 控制报文解码与主题通配符匹配引擎

纯 Python 3.9+ 标准库实现的 MQTT 协议报文解析与主题路由校验引擎，遵循 OASIS MQTT v3.1.1 与 v5.0 协议规范。

## CLI 契约

```bash
python3 -B mqttwire_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- JSON 非法、文件缺失或输入不满足 Schema 时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为以下三者之一：
- `decode_packet`: `{"op": "decode_packet", "hex": str, "protocol_version": 4|5}`（`protocol_version` 可选默认 `4`）。
- `validate_filter`: `{"op": "validate_filter", "filter": str}`。
- `match_topic`: `{"op": "match_topic", "topic": str, "filters": [str]}`。

## 协议规范要求（OASIS MQTT v3.1.1 / v5.0）

- **控制报文解码**：遵循固定报头类型/保留标志位表、变长剩余长度编码、严格单帧无截断无残余字节、`PUBLISH`（QoS/DUP/Topic/Packet ID/v5 Properties/Payload）与 `SUBSCRIBE`（Packet ID/v5 Properties/Topic Filters & Subscription Options）及控制确认报文校验。
- **UTF-8 与主题过滤器**：遵循 OASIS MQTT §1.5.3 UTF-8 字符串禁止字符规则、§4.7.1 通配符层级规则与 §4.7.2 `$` 系统主题隔离规则。
- **错误码**：`INVALID_HEX`、`TRUNCATED`、`TRAILING_BYTES`、`NON_MINIMAL_VBI`、`INVALID_PACKET_TYPE`、`INVALID_FLAGS`、`INVALID_QOS`、`INVALID_PACKET_ID`、`INVALID_UTF8`、`INVALID_TOPIC`、`INVALID_FILTER`、`EMPTY_SUBSCRIPTIONS`、`INVALID_SUB_OPTIONS`。

## 输出契约

- `decode_packet`: `{"op": "decode_packet", "ok": bool, "error_code": str|None, "packet_type": str|None, "flags": int|None, "dup": bool|None, "qos": int|None, "retain": bool|None, "packet_id": int|None, "topic": str|None, "payload_len": int|None, "subscriptions": [{"filter": str, "qos": int}]}`
- `validate_filter`: `{"op": "validate_filter", "valid": bool, "error_code": str|None}`
- `match_topic`: `{"op": "match_topic", "ok": bool, "error_code": str|None, "matched": [str]}`
