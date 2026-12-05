# delegtree · 多智能体委派树状态机

取消语义参照 Python 文档 asyncio「Task Groups」「Task Cancellation」与 Kubernetes「Garbage Collection · Cascading deletion」，死锁按等待图（wait-for graph）成环判定。

## 命令行

```bash
python3 -B delegtree_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组，无参数退出 `2`，均合法退出 `0`，输入不可读、JSON 或 Schema 无效退出 `1`。

## 输入

- 顶层含非空字符串 `name`、非空数组 `tasks` 与 `events`，可选 `max_retries`（0–5，默认 1）。
- 任务含唯一非空字符串 `id`，可选 `parent`（其他任务 ID，默认 `null`，父链不得成环）、`max_retries`（覆盖顶层）与 `join`。
- `join` 为 `{mode, k?}`，`mode` 取 `ALL`、`ANY`、`QUORUM`，仅 `QUORUM` 带 `k`（1 到子任务数）。带 `join` 的任务至少有一个子任务。
- 事件含 `type`（`start`、`succeed`、`fail`、`cancel`、`wait`）与 `task`，仅 `wait` 带 `on`，引用的任务须已声明。

## 状态与规则

- 状态为 `PENDING`、`RUNNING`、`SUCCEEDED`、`FAILED`、`CANCELLED`，后三者为终态。`start` 要求 `PENDING` 且父任务 `RUNNING`，`succeed`、`fail`、`wait` 要求 `RUNNING`。
- 任务进入终态时，未终结的后代全部转为 `CANCELLED`。
- `fail` 在已重试次数小于 `max_retries` 时只把次数加一，保持 `RUNNING`，否则转 `FAILED`。
- 带 `join` 的任务不接受 `succeed`、`fail`，在 `RUNNING` 时由栅栏判定：成功子任务数达到 `ALL` 全部、`ANY` 1 个或 `QUORUM` k 个即 `SUCCEEDED`，剩余未终结子任务已不足以达标即 `FAILED`。
- `wait` 加入 `task` 等待 `on` 的边，`RUNNING` 的 `join` 任务视为等待其未终结子任务，终态任务不在图中。新边成环（含等待自身）时报 `DEADLOCK_DETECTED` 且不加入。
- 终态任务收到同类事件（如 `cancel` 之于 `CANCELLED`）记 `DUPLICATE`，其他事件报 `ALREADY_TERMINAL`，此检查优先。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`steps`、`tasks`、`deadlocks`，输入无效时 `error` 非空、后三项为 `null`。
- `steps` 每项含 `seq`（从 1 起）、`ok`、`code`、`changed`。`ok` 为真时 `code` 取 `null`、`RETRIED`、`DUPLICATE`；拒绝时取 `INVALID_TRANSITION`、`PARENT_NOT_RUNNING`、`JOIN_MANAGED`、`ALREADY_TERMINAL`、`DEADLOCK_DETECTED`。
- `changed` 列出本步前后状态不同的任务 `{task, state}`（取本步结束时状态），按 ID 码点升序，拒绝时为空。
- `tasks` 为最终 `{id, state, retries}`，按 ID 码点升序；`deadlocks` 为 `DEADLOCK_DETECTED` 次数。
