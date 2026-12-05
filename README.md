# h2stream — HTTP/2 流状态机与双级流量控制回放引擎

纯 Python 3.9+ 标准库实现，依据 RFC 9113（HTTP/2）第 5.1 节流状态、5.1.1 流标识符、5.1.2 并发控制、第 6 章帧定义与 6.9 流量控制。以本端视角逐帧回放 send/recv 事件。

## CLI 契约

```bash
python3 -B h2stream_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入一份 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null, "streams": [...]|null, "connection": {...}|null}`。
- JSON 非法、文件缺失或不满足 Schema 时该报告 `valid: false`、三个结果字段为 `null`，整体退出码 `1`；全部合法退出码 `0`。协议错误不属于 Schema 错误，只体现在单帧结果中。

## 输入 Schema

- 顶层：非空字符串 `name`；`role` 为 `"client"`（默认）或 `"server"`，表示本端角色；可选 `settings` 含 `local`、`peer` 两个对象，字段 `initial_window_size`（0..2^31-1，默认 65535）与 `max_concurrent_streams`（非负整数或 `null`，默认 `null` 表示不限）；非空列表 `frames`。
- 帧：`dir` 为 `"send"` 或 `"recv"`；`type` 为 `HEADERS`、`DATA`、`PUSH_PROMISE`、`RST_STREAM`、`WINDOW_UPDATE`、`SETTINGS`、`GOAWAY` 之一；`stream` 为 0..2^31-1 的整数（布尔值不算整数）。
- `HEADERS`、`DATA` 可带 `end_stream`（默认 `false`）；`DATA` 带 `length`（载荷字节数，默认 0）与 `padding`（`null` 表示未置 PADDED 标志，否则为 0..255 的 Pad Length）；`WINDOW_UPDATE` 必带 `increment`（0..2^31-1）；`PUSH_PROMISE` 必带 `promised_stream`；`GOAWAY` 必带 `last_stream_id`；`SETTINGS` 可带 `initial_window_size`（非负整数）与 `max_concurrent_streams`。

## 行为约定

- 客户端发起奇数流（只能用 HEADERS 打开），服务端发起偶数流（只能用 PUSH_PROMISE 预留）；同一发起方的新流 ID 必须严格递增，新 ID 投入使用时，该发起方编号更小且仍为 idle 的流全部转为 closed。
- 状态取值 `idle`、`reserved_local`、`reserved_remote`、`open`、`half_closed_local`、`half_closed_remote`、`closed`；END_STREAM 关闭发送方向，RST_STREAM 与流错误都使流进入 `closed`。
- 连接错误 `PROTOCOL_ERROR`：流 0 上的 HEADERS/DATA/RST_STREAM/PUSH_PROMISE，非 0 流上的 SETTINGS/GOAWAY，idle 流上 HEADERS 以外的帧，奇偶或发起方不符、ID 未递增，reserved 流上的 DATA 或方向不符的 HEADERS，PUSH_PROMISE 的关联流当前不能发送。
- 流错误 `STREAM_CLOSED`：在已关闭的方向或 closed 流上收发 HEADERS/DATA；closed 流上的 WINDOW_UPDATE 与 RST_STREAM 照常接受且不改变任何状态。
- 窗口：连接级收发窗口初始 65535；流级发送窗口取对端 `initial_window_size`，接收窗口取本端值。DATA 计量整个帧载荷（置 PADDED 时含 1 字节 Pad Length 与填充），先判定并扣减连接级窗口，再判流状态，最后判定并扣减流级窗口；超出连接级为连接错误，超出流级为流错误，均为 `FLOW_CONTROL_ERROR`。
- `WINDOW_UPDATE` 增量为 0 报 `PROTOCOL_ERROR`，窗口加增量超过 2^31-1 报 `FLOW_CONTROL_ERROR`；流 0 上为连接错误，其余为流错误。
- `SETTINGS_INITIAL_WINDOW_SIZE` 立即生效（不等 ACK）：收到时按差值调整所有非 closed 流的发送窗口，发出时调整接收窗口，结果可以为负；取值或调整后任一窗口超过 2^31-1 为连接错误 `FLOW_CONTROL_ERROR`。连接级窗口不受影响。
- 并发：一端发起且处于 `open`、`half_closed_*` 的流数不得超过另一端的 `max_concurrent_streams`；新流打开或 reserved 流转入 half-closed 时超限为流错误 `REFUSED_STREAM`，该 ID 仍记为已用。
- GOAWAY：接收方此后新开或预留且 ID 大于 `last_stream_id` 的流为流错误 `REFUSED_STREAM`；该接收方已发起、ID 更大的流在收发 GOAWAY 时转为 closed；多次 GOAWAY 取最小值。连接错误之后的帧一律不再处理。

## 输出

- `results[i]`：`{"index": int, "status": "accepted"|"stream_error"|"connection_error"|"ignored", "error_code": str|null, "stream_state": str|null}`；`stream_state` 为处理后该帧所在流（PUSH_PROMISE 取被预留流）的状态，流 0 上的帧、SETTINGS、GOAWAY 与 ignored 为 `null`。
- `streams`：曾被打开、预留或拒绝的流，按 `id` 升序列出 `{"id", "state", "send_window", "recv_window"}`。
- `connection`：`{"send_window": int, "recv_window": int, "error_code": str|null}`，`error_code` 为首个连接错误。
