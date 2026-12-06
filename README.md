# h3prio · HTTP/3 可扩展优先级调度

依据 RFC 9218（§4 参数、§5 `Priority` 头、§7 `PRIORITY_UPDATE`、§10 服务端调度）与 RFC 8941 §3.2、§4.2 Dictionary。

## 命令行

```bash
python3 -B h3prio_check.py <input1.json> [input2.json ...]
```

输出按参数顺序的 JSON 数组。无参数退出 `2`，全部合法退出 `0`，任一文件不可读或无效退出 `1`。

## 输入

- 顶层：非空 `name`，非空 `events` 数组。
- 事件含 `op`（`open`/`update`）、`at`（整数 tick，0..10000，不递减）、`stream`（非负整数）。
- `open` 另含 `size`（1..1000 个发送单元）与可选 `priority`（请求的 `Priority` 头原文）。
- `update` 表示 request stream 形式的 `PRIORITY_UPDATE`，`priority` 为 Priority Field Value 原文。

## 常量与约定

- 默认 `u=3`、`i=false`，`u` 取 0..7，越小越优先。
- 每个 tick 先按顺序处理 `at` 等于该 tick 的事件，再发送一个单元；无数据可发记 `null`。
- 同一 urgency 内非增量流先于增量流；增量流按流 ID 循环轮转，每个 urgency 各记上次服务的流。
- `PRIORITY_UPDATE` 按 §7 整体替换优先级；引用未打开的流时缓冲最近一次，打开时覆盖请求头。
- `error` 以错误码开头：`SCHEMA_ERROR`（结构或取值）、`H3_ID_ERROR`（RFC 9218 §7.2 流 ID 类型不符）、`H3_STREAM_CREATION_ERROR`（同一流重复打开）、`H3_GENERAL_PROTOCOL_ERROR`（帧内字段值解析失败）。

## 输出

报告含 `file`、`name`、`valid`、`error`、`timeline`、`streams`、`updates`，无效时 `error` 非空、后三项为 `null`。

- `timeline`：每个 tick 发送的流 ID。
- `streams`：按流 ID 升序，项含 `stream`、`urgency`、`incremental`（终值）、`opened_at`、`finished_at`。
- `updates`：固定含 `applied`、`buffered`、`ignored`（目标流已发完）三个计数。
