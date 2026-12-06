# scxmlrun

Python 3.9+，仅标准库。

## CLI
`python3 -B scxmlrun_check.py <fixture.json> [--json]`
两种调用均输出 JSON。退出码 0 成功，1 回放失败，2 用法错误。

## 输入
顶层 `states` 为状态数组，`initial` 可省，`events` 为外部事件名数组。
状态含唯一 `id` 和 `type`，类型有 atomic（默认）、compound、
parallel、final、shallow、deep。嵌套状态放在 `states`。
compound 可声明 `initial`、`initial_actions`，初始态默认首个子态。
历史节点含 `default` 对象，内含 `target` 和可选 `actions`。
`initial` 和 `target` 用单个 ID 或 ID 数组。
状态动作放在 `onEntry`、`onExit` 数组。
`transitions` 每条可含 `event`、`in`、`target`、`type`、`actions`。
`event` 可列空白分隔的描述符，`in` 是活动态 ID。
`type` 可取 external（默认）或 internal。省略目标表示无目标。
动作是日志字符串或 `{"raise":"事件名"}`。

## 输出
`steps` 每项为 `{event,active}`。首项 event 为 null。
active 是按文档序排列的活动叶态 ID。顶层终态后结束回放。
`trace` 为日志字符串数组。成功时 `error` 为 null。

## 错误
失败时两数组为空，`error` 取以下之一。
`INVALID_FIXTURE`、`INVALID_STATE`、`DUPLICATE_ID`、`INVALID_INITIAL`、
`UNKNOWN_TARGET`、`INVALID_TARGET_SET`、`INVALID_HISTORY`、`INVALID_TRANSITION`、
`MICROSTEP_LOOP`、`MICROSTEP_LIMIT`（稳定化最多 10000 次微步）。

依据 [W3C SCXML 1.0](https://www.w3.org/TR/scxml/) 第 3 章及附录 D。
