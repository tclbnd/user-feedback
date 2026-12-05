# sshchan · SSH 通道回放

从本端视角回放同一 SSH 连接上的通道事件。协议以 [RFC 4254 §5](https://datatracker.ietf.org/doc/html/rfc4254#section-5) 为准，§5.1 定义打开与确认，§5.2 定义数据和窗口，§5.3 定义 EOF 与关闭。

## 命令行

```bash
python3 -B sshchan_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 为按参数顺序排列的 JSON 数组。无参数打印用法并退出 `2`，全部输入合法退出 `0`，有文件不可读、JSON 错误或 Schema 错误则退出 `1`。协议拒绝记录在事件结果中。

## 输入

- 顶层含非空字符串 `name`、非空事件数组 `events` 与整数 `max_channels`（1–256，默认 4）。可分配的通道号为 0 至 `max_channels-1`。
- 每个事件带字符串 `op`。下列数值字段为 uint32（不含布尔值），除 `open` 外均带本端 `channel`。
- `open` 带本端接收 `window` 与 `max_packet`（≥1）。
- `confirm` 带对端 `sender`、`window`、`max_packet`（≥1）。`failure` 带 `reason`（1–4）。
- `send_data`、`recv_data` 带字节数 `length`（≥1），可选扩展数据类型 `ext`（≥1，默认 `null`）。
- `send_adjust`、`recv_adjust` 带窗口增量 `bytes`。`send_eof`、`recv_eof`、`send_close`、`recv_close` 无额外字段。

## 回放结果

每份报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`results`、`channels`、`totals`。文件无效时 `valid` 为 false，`error` 为错误说明，后三项为 `null`。

- `results` 与事件同序，每项含 `op: str`、`ok: bool`、`code: str`、`channel: int|null`、`send_window: int|null`、`recv_window: int|null`。`open` 的 `channel` 为分配结果，失败为 `null`。窗口取事件后的值，尚未建立或已释放的窗口用 `null`。
- `code` 为 `OK` 时 `ok` 为 true。其余值为 `UNKNOWN_CHANNEL`、`NOT_OPEN`、`RESOURCE_SHORTAGE`、`PROTOCOL_ERROR`、`CLOSED`、`EOF_SENT`、`INVALID_ADJUST`、`WINDOW_OVERFLOW`、`PACKET_TOO_LARGE`、`WINDOW_EXCEEDED`。
- `channels` 按 `id` 升序，每项含 `id: int`、`state: str`、`peer_id: int|null`、两个窗口及 `local_eof: bool`、`remote_eof: bool`。状态为 `opening`、`open`、`close_sent` 或 `close_received`。
- `totals` 含整数 `bytes_sent`、`bytes_received`，累计成功收发的普通与扩展数据字节数。

打开时分配最小空闲编号，打开失败或完成关闭后编号可复用。零增量为 `INVALID_ADJUST`，协议拒绝不变更通道或计数。
