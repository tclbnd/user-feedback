# socks5x — RFC 1928 / RFC 1929 SOCKS5 代理握手、认证与 UDP 封装状态机

纯 Python 3.9+ 标准库实现的 SOCKS5 代理服务端协议状态机与 UDP 封装头解析引擎，遵循 RFC 1928 与 RFC 1929 规范。

## CLI 契约

```bash
python3 -B socks5x_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项 `op` 为：
- `run_session`: `{"op": "run_session", "server_methods": [int], "credentials": {str: str}, "frames": [str]}`（`credentials` 可选默认 `{}`）。
- `parse_udp`: `{"op": "parse_udp", "hex": str}`。

## 协议规范要求（RFC 1928 / RFC 1929）

- **握手与认证状态机**：依次校验 `GREETING`（版本 `0x05`、按 `server_methods` 偏好顺序协商方法、无匹配回 `05ff` 关闭）、`AUTH`（RFC 1929 版本 `0x01` 用户名密码认证、成败分别回 `0100`/`0101`）与 `REQUEST`（`VER=0x05`、`RSV=0x00`、`CONNECT/BIND/UDP_ASSOCIATE`、IPv4/Domain/IPv6 地址族及 `REP=0x00/0x07/0x08` 应答）。
- **UDP 封装头**：遵循 RFC 1928 §7 校验 `RSV=0x0000`、`FRAG=0x00`（拒绝分片报文）、合法地址族与负载提取。
- **错误码**：`INVALID_HEX`、`TRUNCATED`、`TRAILING_BYTES`、`INVALID_VERSION`、`INVALID_RESERVED`、`INVALID_STATE`、`NO_ACCEPTABLE_METHOD`、`AUTH_FAILED`、`UNSUPPORTED_COMMAND`、`UNSUPPORTED_ATYP`、`INVALID_DOMAIN`、`FRAGMENTATION_UNSUPPORTED`。

## 输出契约

- `run_session`: `{"op": "run_session", "final_state": str, "steps": [{"ok": bool, "stage": str, "error_code": str|None, "reply_hex": str|None, "selected_method": int|None, "authenticated_user": str|None, "command": str|None, "atyp": str|None, "dst_addr": str|None, "dst_port": int|None}]}`
- `parse_udp`: `{"op": "parse_udp", "ok": bool, "error_code": str|None, "atyp": str|None, "dst_addr": str|None, "dst_port": int|None, "payload_len": int|None, "payload_hex": str|None}`
