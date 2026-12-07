# sagaflow

## CLI

`python3 -B sagaflow_check.py [--json] fixture.json`
JSON 输出。有效回放 0，报告错误 1，用法错误 2。

## 输入

- `name/steps/events`，可选 `wal`。
- steps 按阶段排列，单步为对象，并行组为数组。
- 步骤 `id/kind/action/compensate?/after?/attempts?`。
- kind 为 `compensatable/pivot/retriable`。
- after 加依赖 ID；attempts 为前向总尝试数，默认 3。
- 回执 `event_id/step/phase/attempt/result`。
- phase 为 `forward/compensate`；attempt 从 1 起；result 为 `ok/fail/timeout`。
- 仅已提交或超时未决的可补偿步进入补偿。

## 输出

- `name/error/status/pivot/steps/commands/pending/trace/wal`。
- status 为 `RUNNING/COMMITTED/COMPENSATING/COMPENSATED/MANUAL_RECOVERY`。
- pivot 为已提交的枢轴 ID 或 null；steps 为 ID 到状态的映射。
- 步骤另有 `WAITING/FAILED/UNCERTAIN/CANCELLED/EXHAUSTED`。
- commands 为新增派发，pending 为未决命令；含 `seq/step/phase/attempt/action`。
- trace 含 `event_id/step/kind`，kind 为 `LATE_COMMIT`。
- wal 含 `workflow/events`，恢复需原定义。

## 错误与资料

`error` 取 `INVALID_FIXTURE/DUPLICATE_STEP/UNKNOWN_DEP/CYCLE/MULTIPLE_PIVOTS/BAD_ORDER/MISSING_COMPENSATION/BAD_EVENT/BAD_WAL`。
Garcia-Molina & Salem，Sagas，doi:10.1145/38713.38742。
Chris Richardson，Microservices Patterns，Saga 与 Idempotent Consumer。
