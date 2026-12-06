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
- 结果 `{index, type, ok, error_code, run_id, status}`，被拒绝事件的 `status` 为该 Run 拒绝后的当前状态。
- 执行 `{run_id, thread_id, status, created_at, expires_at, ended_at, pending_tool_calls}`。
  - `pending_tool_calls` 非空即表示该轮工具调用尚未收齐回传，工作台应禁止发起下一轮答复；为空且状态非终态时才允许继续。
- 步骤 `{step_id, run_id, type, status, message_id, tool_call_ids}`，类型为 `message_creation | tool_calls`，状态为 `in_progress | completed | cancelled`。
- 线程 `{thread_id, messages}`
- 状态 `cancelled, cancelling, completed, expired, failed, in_progress, queued, requires_action`
- 标识 `<run_id>/step_<n>` 从 `1` 起。Run 按 `(created_at, run_id)` 升序，步骤按所属 Run 及序号，线程按 `thread_id`。

## 状态机

- `start`：`queued → in_progress`；`assistant_message`、`require_action` 仅在 `in_progress` 下追加步骤，后者转入 `requires_action` 并登记 `pending_tool_calls`。
- `submit_tool_outputs`：仅在 `requires_action` 下受理，且一次必须覆盖该步登记的全部 `tool_call_ids`（顺序不限）。通过后所有步骤置 `completed`、清空 `pending_tool_calls` 并回到 `in_progress`；任一校验失败则状态原样停留在 `requires_action`。
- `complete | fail`：`in_progress` 进入 `completed | failed`。`fail` 时仍在进行的步骤置 `cancelled`。
- `cancel`：第一段把 `queued | in_progress | requires_action` 置为 `cancelling`，第二段才落为 `cancelled` 并记录 `ended_at`，进行中的步骤置 `cancelled`。
- 过期：每个事件回放前惰性清理，`now >= expires_at` 的非终态 Run 直接落为 `expired`，`ended_at` 取 `expires_at`，进行中的步骤置 `cancelled`；之后针对该 Run 的事件一律回 `RUN_EXPIRED`。
- 终态（`completed | failed | cancelled | expired`）与 `cancelling` 下除再次 `cancel` 外的事件均回 `INVALID_TRANSITION`。

## 错误码

- `ACTIVE_RUN_EXISTS`：同线程已有 `queued | in_progress` 的 Run，拒绝再建。
- `THREAD_LOCKED`：线程仍被未结束的 Run（含 `requires_action`、`cancelling`）占用，拒绝写入用户消息。
- `RUN_NOT_FOUND`：事件引用的 `run_id` 从未创建成功。
- `INVALID_TRANSITION`：事件与 Run 当前状态不允许的转移。
- `RUN_EXPIRED`：Run 已过期（`now >= expires_at`），不再受理。
- `UNKNOWN_TOOL_CALL`：提交了未在 `require_action` 中登记的 `tool_call_id`。
- `DUPLICATE_TOOL_OUTPUT`：同一次提交内重复回传同一个 `tool_call_id`。
- `MISSING_TOOL_OUTPUT`：提交只覆盖了部分待回传调用，仍有工具结果在途。
