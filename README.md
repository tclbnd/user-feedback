# stunmsg — RFC 5389 / RFC 8489 STUN 二进制报文编解码与完整性校验器

纯 Python 3.9+ 标准库实现的 STUN 协议二进制报文编解码与完整性验证引擎，遵循 RFC 5389 与 RFC 8489 规范。

## CLI 契约

```bash
python3 -B stunmsg_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `decode`: `{"op": "decode", "hex": str, "key": str|None}`（`key` 可选，作为短凭证 UTF-8 密钥校验 `MESSAGE-INTEGRITY`）。
- `encode`: `{"op": "encode", "method": int, "msg_class": "request"|"indication"|"success_response"|"error_response", "transaction_id": str, "attributes": [...], "key": str|None, "add_fingerprint": bool}`。

## 协议规范要求（RFC 5389 / RFC 8489）

- **头部与位编码**：遵循 §6 固定 20 字节头部、顶两位为 `00`、Method/Class 非连续位拆装、4 字节对齐长度及 Magic Cookie `0x2112A442`。
- **属性与校验**：遵循 §15 TLV 4 字节零填充边界、理解必选属性（`< 0x8000`）追踪、`MAPPED-ADDRESS (0x0001)`、`XOR-MAPPED-ADDRESS (0x0020)`（IPv4/IPv6）、`USERNAME (0x0006)`、`SOFTWARE (0x8022)`、`ERROR-CODE (0x0009)`、`MESSAGE-INTEGRITY (0x0008)` 与末尾 `FINGERPRINT (0x8028)` 校验及编码顺序。
- **错误码**：`INVALID_HEX`、`TRUNCATED`、`TRAILING_BYTES`、`INVALID_TOP_BITS`、`UNALIGNED_LENGTH`、`INVALID_COOKIE`、`INVALID_ATTRIBUTE`、`MISPLACED_FINGERPRINT`、`INVALID_TXID`。

## 输出契约

- `decode`: `{"op": "decode", "ok": bool, "error_code": str|None, "method": int|None, "msg_class": str|None, "transaction_id": str|None, "attributes": [...], "integrity_valid": bool|None, "fingerprint_valid": bool|None, "unknown_comprehension_required": [str]}`
- `encode`: `{"op": "encode", "ok": bool, "error_code": str|None, "hex": str|None}`
