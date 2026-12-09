# h2stream

多连接封装 HTTP/2 (RFC 9113) 二进制帧流与原子头块流式解析器。支持 64 条并发逻辑连接（连接号 `0` 至 `63`），可在任意字节切分边界下保证严格一致的状态机解析与单连接错误隔离。

## 命令入口

```bash
make all
./h2stream parse <file|-> [--chunk-size N] [--rand-chunk SEED MAX] [--report-rss]
./h2stream bench
make test       # 基础冒烟测试
make check      # 全量功能 / 分片一致性 / 内存测试
make asan       # sanitizer 冒烟测试
make asan-check # 全量测试（ASan + UBSan，halt-on-error）
```

`--report-rss` 在解析结束后向 stderr 输出本进程峰值驻留内存（`peak_rss_kib=...`，macOS 取 Mach task info，Linux 取 `VmHWM`），用于内存验收，不影响 NDJSON 输出与退出码。

## 线格式规范

### 1. 外层多连接封装帧

输入流由连续的外层帧拼接而成，每帧 6 字节头 + `chunk_len` 字节：
- 2 字节魔数：ASCII `"H2"`（`0x48, 0x32`）
- 2 字节大端无符号 `conn_id`（合法范围 `0..63`）
- 2 字节大端无符号 `chunk_len`（`0..65535`）
- 紧随 `chunk_len` 字节归属连接 `conn_id` 的原始 RFC 9113 二进制帧流。

若外层魔数错误或 `conn_id >= 64`，输出 `{"conn":-1,"type":"error","code":"BAD_MUX"}` 并以退出码 `1` 终止；外层帧截断则输出 `{"conn":-1,"type":"error","code":"TRUNCATED"}` 并以退出码 `1` 终止。

### 2. 内层 HTTP/2 (RFC 9113) 9 字节帧头与严格校验

每条连接维护独立的帧解析状态、原子 `HEADERS+CONTINUATION` 头块状态、流关闭状态集合（跟踪已 `END_STREAM` 的流 ID）与连接级流控窗口（初始值 `65535`，最大合法值 `2147483647` 即 `2^31 - 1`）：

- **9 字节帧头**：24 位大端无符号 `length`、`type`（u8）、`flags`（u8）、32 位大端 `stream_id`（最高保留位 R 掩去，取低 31 位）：
  - `length > 16384`（默认 `MAX_FRAME_SIZE`）→ 连接报错 `FRAME_TOO_LARGE`；
  - 支持的帧类型：`DATA (0x0)`、`HEADERS (0x1)`、`PRIORITY (0x2)`、`RST_STREAM (0x3)`、`SETTINGS (0x4)`、`PING (0x6)`、`GOAWAY (0x7)`、`WINDOW_UPDATE (0x8)`、`CONTINUATION (0x9)`；其他未知类型若不在未闭合头块期可安全跳过负载（不输出事件），但若正处于未闭合头块期 → `BAD_CONTINUATION`。
- **原子头块 (`HEADERS` + `CONTINUATION`)**：
  - 当收到 `HEADERS (0x1)` 且未设置 `END_HEADERS (0x04)` 标志时，连接进入等待续传头块态（记录 `hdr_stream = stream_id` 并累计头块净荷哈希与字节数）；
  - 在等待续传头块态期间，**下一帧必须是同 `stream_id` 的 `CONTINUATION (0x9)` 帧**，任何其他类型帧或不同 `stream_id` 的 `CONTINUATION` → `BAD_CONTINUATION`；
  - 非等待续传头块态时收到 `CONTINUATION (0x9)` → `BAD_CONTINUATION`；
  - 直到收到带 `END_HEADERS (0x04)` 的 `HEADERS` 或 `CONTINUATION` 帧，输出合并后的单条 `headers` 事件（携带整个原子头块净荷的合并字节数与 FNV-64 摘要，`end_stream` 为初始 `HEADERS` 帧的 `END_STREAM (0x01)` 标志）。
- **流与帧类型专属校验**：
  - `DATA (0x0)`：`stream_id == 0` → `BAD_STREAM`；若该流此前已收到 `END_STREAM` 或 `RST_STREAM` → `STREAM_CLOSED`；若置 `PADDED (0x08)`，负载首字节为 `pad_len`，须满足 `length >= 1` 且 `pad_len < length`（否则 → `BAD_PADDING`），输出时统计剔除 `pad_len` 字节及首字节后的净荷字节数与 FNV-64；若置 `END_STREAM (0x01)` 标记该流关闭；
  - `HEADERS (0x1)`：`stream_id == 0` → `BAD_STREAM`；若该流已关闭 → `STREAM_CLOSED`；若置 `PADDED (0x08)` 占首字节 `pad_len`，若置 `PRIORITY (0x20)` 占 5 字节（4 字节依赖流 ID 低 31 位 + 1 字节权重），若依赖流 ID 等于自身 `stream_id` → `BAD_PRIORITY`；要求 `overhead + pad_len <= length`（否则 → `BAD_PADDING`）；
  - `PRIORITY (0x2)`：`stream_id == 0` → `BAD_STREAM`；`length != 5` → `BAD_CONTROL`；依赖流 ID（低 31 位）等于自身 `stream_id` → `BAD_PRIORITY`；
  - `RST_STREAM (0x3)`：`stream_id == 0` → `BAD_STREAM`；`length != 4` → `BAD_CONTROL`；标记该流关闭；
  - `SETTINGS (0x4)`：`stream_id != 0` → `BAD_CONTROL`；若置 `ACK (0x01)` 须 `length == 0`，否则 `length % 6 == 0`（违反 → `BAD_CONTROL`）；
  - `PING (0x6)`：`stream_id != 0` 或 `length != 8` → `BAD_CONTROL`；
  - `GOAWAY (0x7)`：`stream_id != 0` 或 `length < 8` → `BAD_CONTROL`；
  - `WINDOW_UPDATE (0x8)`：`length != 4` → `BAD_CONTROL`；31 位增量 `inc == 0` → `FLOW_OVERFLOW`；当 `stream_id == 0` 时累加连接窗口 `conn_win += inc`，若 `conn_win > 2147483647` → `FLOW_OVERFLOW`。
- **单连接隔离与流尾截断**：
  - 连接触发任意错误后立即输出 `{"conn":c,"type":"error","code":"<CODE>"}` 并永久关闭该连接（后续数据丢弃，不影响其余连接）；
  - EOF 时若某正常连接残留半截帧头/负载，或仍处于未闭合头块等待态，按连接号升序输出 `{"conn":c,"type":"error","code":"TRUNCATED"}`。

## 输出格式（NDJSON）

摘要统一使用 64 位 FNV-1a（16 位小写十六进制）：
- `{"conn":c,"stream":s,"type":"data","end_stream":0|1,"bytes":N,"fnv64":"..."}`
- `{"conn":c,"stream":s,"type":"headers","end_stream":0|1,"bytes":N,"fnv64":"..."}`
- `{"conn":c,"stream":s,"type":"priority"|"rst_stream"|"settings"|"ping"|"goaway"|"window_update","bytes":N,"fnv64":"..."}`
- `{"conn":c,"type":"error","code":"..."}`

无外层错误时退出码为 `0`。

## Benchmark

`./h2stream bench` 流式生成并经**同一套生产解析状态机**解析 32 MiB（`33,554,432` 字节）多连接混合 HTTP/2 帧流（DATA / HEADERS / SETTINGS / PING，8 条连接交错、流 ID 单调不复用），全程不落地、不缓存整份输入，输出 JSON：`{"ok":true,"bytes":33554432,"events":...,"digest":"...","seconds":...,"mib_per_sec":...}`。标准目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
