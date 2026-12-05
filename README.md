# coapwire — CoAP 报文编解码与分块传输重组

纯 Python 3.9+ 标准库实现，遵循 RFC 7252（CoAP 报文格式与选项）与 RFC 7959（Block-wise 传输）。

## CLI 契约

```bash
python3 -B coapwire_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema（非偶数长度十六进制串、未知 `op`、字段类型错误）时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。协议层拒收只体现在单条结果的 `ok: false`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`，操作按顺序独立执行：
- `{"op": "decode", "hex": str}`：解码一条 UDP 载荷中的 CoAP 报文。
- `{"op": "encode", "message": Message}`：`Message` 含 `type`（`CON`/`NON`/`ACK`/`RST`）、`code`（`"c.dd"`，dd 为 `00..31`）、`mid`（`0..65535`）、`token`（十六进制，默认 `""`）、`options`（`[{"number": 1..65535, "value": hex}]`，默认 `[]`，可乱序）、`payload`（十六进制，默认 `""`）。
- `{"op": "reassemble", "block": "block1"|"block2", "parts": [hex, ...]}`：按到达顺序重组分块报文的载荷。

## 行为约定

- 编码时选项按编号升序稳定排序，Delta 与 Length 一律使用最短的扩展形式；编码结果须能被本模块的 `decode` 接受，否则返回解码时的同一错误码。
- 解码输出只保留被识别的选项，按报文出现顺序；未被识别的选项依 RFC 7252 §5.4.1 区分关键（编号为奇数）与可选处理，长度越界与不可重复选项的重复出现按 §5.4.3、§5.4.5 处理。
- 分块选项值为无符号整数（0–3 字节，空值为 0），`NUM`/`M`/`SZX` 含义与块大小按 RFC 7959 §2.2；`block2` 需检查各块 ETag 一致（缺失视为空值参与比较）。

## 输出与错误码

- `decode`：`{"op", "ok": true, "error_code": null, "message": {"type", "code", "mid", "token", "options", "payload"}}`，十六进制一律小写。
- `encode`：`{..., "hex": str}`；`reassemble`：`{..., "payload": hex, "size": int, "blocks": int}`。
- 失败只输出 `{"op": str, "ok": false, "error_code": str}`，错误码：`TRUNCATED`、`BAD_VERSION`、`BAD_TOKEN_LENGTH`、`BAD_EMPTY`、`BAD_CODE`（类 1、6、7 保留）、`BAD_OPTION`、`BAD_PAYLOAD_MARKER`、`BAD_BLOCK`（缺少分块选项或 `SZX=7`）、`OUT_OF_ORDER`、`BLOCK_SIZE_MISMATCH`、`ETAG_CHANGED`、`EXTRA_BLOCK`（终结块之后仍有分块）、`INCOMPLETE`。
- 单条报文内的检查顺序：长度、版本、Token 长度、空消息、保留码、选项与 Payload 标记；重组时按分块到达顺序逐块检查。
