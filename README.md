# kafkagroup — Kafka 消费组分配策略、协作式再平衡与事务读隔离引擎

纯 Python 3.9+ 标准库实现，语义对齐 Apache Kafka 官方文档 *Consumer Configs*（`partition.assignment.strategy`、`isolation.level`）、KIP-429（Incremental Cooperative Rebalancing）、KIP-98（Exactly Once Delivery and Transactional Messaging）与 Kafka 协议错误码定义。

## CLI 契约

```bash
python3 -B kafkagroup_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema 时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。协议层面的拒绝不属于 Schema 错误，只体现在事件结果的 `ok: false`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`。`strategy` 取 `range`、`roundrobin`、`cooperative-sticky`；`topics` 为 `{topic: 分区数}`（正整数）；分区写作 `[topic, partition]`；`subscription` 为非空主题列表，只能引用 `topics` 中的主题。

- `{"op": "assign", "strategy", "topics", "members": [{"id": str, "subscription", "owned": [[t, p]]=[], "generation": int=-1}]}`：`owned` 为成员上报的上一轮已持有分区。
- `{"op": "group", "strategy", "topics", "session_timeout_ms": int=10000, "events": [...]}`：事件均带非递减的毫秒时间 `now`，类型为 `join`（`member`、`subscription`）、`leave`（`member`）、`heartbeat`（`member`、`generation`）、`commit`（`member`、`generation`、`offsets: [[t, p, offset]]`，offset 为非负整数）、`tick`。
- `{"op": "lso", "high_watermark": int, "records": [{"offset": int, "kind": "data"|"commit"|"abort"="data", "transactional": bool, "pid": int}]}`：offset 严格递增；`transactional` 对数据记录默认 `false`，控制记录恒为事务记录；事务记录必须带 `pid`；`high_watermark` 不超过最后 offset 加 1。

## 行为约定

- `range` 与 `roundrobin` 遵循 Kafka `RangeAssignor`、`RoundRobinAssignor`，成员按 `id` 字典序，分区按 (topic, partition) 排序；二者为 eager 协议，每轮撤销全部已持有分区。
- `cooperative-sticky` 遵循 KIP-429：保留仍有效的已持有分区（多人上报同一分区时取 `generation` 最大者，相同取 `id` 较小者），其余分区依次分给当前分区数最少的订阅成员（相同取 `id` 较小者），之后当某成员比另一可承接成员多 2 个及以上时，从前者迁出其可迁出的最大分区，直到不再满足；本轮不直接下发从其他成员迁来的分区。
- 消费组：成员变更（加入、订阅变化、离开、超时）触发再平衡，每轮 `generation` 加 1，协作式需要第二轮时紧接着再加 1；每个事件处理前先移除 `最近一次 join/heartbeat/成功 commit 时间 + session_timeout_ms <= now` 的成员。同成员同订阅重复 `join` 只刷新心跳。
- 事务读隔离遵循 KIP-98：`lso` 为最早未完成事务首条 offset 与 `high_watermark` 的较小值，控制记录在 `high_watermark` 之前才算完成。

## 输出与错误码

- 每个结果含 `{"op": str, "ok": true, "error_code": null}`。`assign` 追加 `assignment`（本轮下发）、`revoked`、`pending`（待下一轮下发）三个 `{member: [[t, p]]}`（成员按 `id` 排序、分区升序、所有成员都出现）以及 `followup_required: bool`、`moved: int`（有效旧持有者与目标持有者不同的分区数）。
- `group` 追加 `events`（每个 `{"type", "ok", "error_code", "expired": [id], "rebalances": int, "generation": int}`）与最终 `generation`、`members`、`assignment`、`committed: [[t, p, offset]]`（升序）。
- `lso` 追加 `high_watermark`、`lso`、`read_committed` 与 `read_uncommitted`（可读数据记录 offset 升序）、`aborted_transactions: [{"pid", "first_offset"}]`（首条 offset 小于 `lso` 的已中止事务，按首条 offset 升序）。
- 事件错误码：`UNKNOWN_MEMBER_ID`、`ILLEGAL_GENERATION`、`PARTITION_NOT_ASSIGNED`，校验顺序与 Kafka 协调器一致。
