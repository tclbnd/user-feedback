# runthread · 线程会话回放

状态术语参考 OpenAI Assistants API 的 Runs、Run Steps 与 Submit tool outputs。

## 命令行

```bash
python3 -B runthread_check.py <input.json> [input.json ...]
```

stdout 为按输入顺序排列的 JSON 数组。无参数退出 `2`，文件、JSON 或 Schema 有误退出 `1`，其余退出 `0`。事件拒绝记入 `error_code`。

## 输入

- 文档 `{name, events}`，事件共用 `{type, now}`，时间单位为秒。
- `create_run {thread_id, run_id, expires_in?}`，默认 `600`。
- `start | complete | fail | cancel {run_id}`
- `create_message {thread_id, message_id}`、`assistant_message {run_id, message_id}`
- `require_action {run_id, tool_call_ids}`
- `submit_tool_outputs {run_id, tool_outputs: [{tool_call_id, output}]}`

## 输出

- 报告 `{file, name, valid, error, results, runs, steps, threads}`，输入无效时后四项为 `null`。
- 结果 `{index, type, ok, error_code, run_id, status}`
- 执行 `{run_id, thread_id, status, created_at, expires_at, ended_at, pending_tool_calls}`
- 步骤 `{step_id, run_id, type, status, message_id, tool_call_ids}`，类型为 `message_creation | tool_calls`。
- 线程 `{thread_id, messages}`
- 状态 `cancelled, cancelling, completed, expired, failed, in_progress, queued, requires_action`
- 标识 `<run_id>/step_<n>` 从 `1` 起。Run 按 `(created_at, run_id)` 升序，步骤按所属 Run 及序号，线程按 `thread_id`。

## 错误码

`ACTIVE_RUN_EXISTS, DUPLICATE_TOOL_OUTPUT, INVALID_TRANSITION, MISSING_TOOL_OUTPUT,`
`RUN_EXPIRED, RUN_NOT_FOUND, THREAD_LOCKED, UNKNOWN_TOOL_CALL`
