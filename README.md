# amqproute · AMQP 路由与死信回放

依据 AMQP 0-9-1 规范 §3.1.3（交换机）与 basic.qos/ack/nack/reject，及 RabbitMQ 文档 Exchanges、Consumer Prefetch、Confirms、Dead Letter Exchanges、TTL。

## 命令行

```bash
python3 -B amqproute_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入与口径

- 顶层含非空 `name`、`exchanges`（`{name, type}`，type 为 `direct`/`topic`/`fanout`/`headers`）、`queues`（`{name, ttl, dlx, dlrk}`，`ttl` 为正整数毫秒，后三项默认 `null`），名称唯一；`bindings` 默认 `[]`，每项 `{exchange, queue, key: "", args: {}}`。
- `args`、`headers` 值为字符串或整数，`x-match` 取 `all`（默认）或 `any`。
- 非空 `events` 每项含 `op` 与单调不减的非负整数 `at`。`publish` 带 `exchange`、`key: ""`、`headers: {}` 与唯一 `id`；`consume` 带 `queue`、`consumer`、`prefetch`（默认 `0` 即不限），队列与 consumer 各只声明一次。
- `ack`/`nack`/`reject` 带已声明的 `consumer` 与正整数 `tag`；`ack`、`nack` 可带 `multiple: false`，`reject` 不得带；`nack`、`reject` 的 `requeue` 默认 `true`。`tick` 只推进时间。
- 事件依次回收过期消息、执行、投递，消息入队满 `ttl` 毫秒即过期。
- 投递按队列名升序、受 `prefetch` 约束，`tag` 按 consumer 从 1 递增；`tag` 不在其未确认集合内为 `PRECONDITION_FAILED`，状态不变。重排消息按原入队先后归位并置 `redelivered`。
- 过期（`expired`）或拒绝且不重排（`rejected`）的消息在队列有 `dlx` 时更新 `x-death` 后转发，`dlrk` 为 `null` 则沿用当前路由键，否则丢弃。死信环路不再入队。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, results, queues}`，无效时后两项为 `null`。
- `results[i]` 为 `{op, code, routed, deliveries, dead}`，`code` 取 `OK`、`NO_ROUTE`、`PRECONDITION_FAILED`；`routed` 仅 `publish` 给出升序队列名，其余为 `null`；`deliveries` 每项 `{consumer, tag: int, message, queue, redelivered: bool}`。
- `dead` 按发生顺序每项 `{message, queue, reason, to, cycled, x_death}`，`to`、`cycled` 为升序队列名，`x_death` 为更新后 `[{queue, reason, count: int}]`（最新在前）。
- `queues` 按名称升序每项 `{name, ready: [id], unacked: [按 tag 升序的 id]}`。
