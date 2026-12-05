# replaywf — 工作流事件历史确定性回放与分叉诊断

纯 Python 3.9+ 标准库实现。回放语义参照 Temporal 的 Workflow 确定性约束：给定一份事件历史与新版工作流代码产生的命令序列，判断新代码能否在旧历史上确定性重放，并给出分叉位置。

## CLI 契约

```bash
python3 -B replaywf_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema（未知事件类型或命令、缺字段）时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`，每项为 `{"op": "replay", "history": [Event], "workflow": [Step]}`。
- 命令事件：`ActivityScheduled{activity_id, activity_type, input}`、`TimerStarted{timer_id, duration}`、`SideEffectRecorded{side_effect_id, value}`、`SearchAttrUpserted{attrs}`、`MarkerRecorded{change_id, version}`、`WorkflowCompleted{result}`、`ContinuedAsNew{input}`。
- 其他事件：`WorkflowStarted`、`WorkflowTaskCompleted`（任务边界）、`ActivityCompleted`、`TimerFired`、`SignalReceived{name}`、`CancelRequested`。每个事件另有整数 `id` 与 `type`。
- 步骤：`ScheduleActivity{activity_id, activity_type, input}`、`StartTimer{timer_id, duration}`、`RecordSideEffect{side_effect_id}`、`UpsertSearchAttr{attrs}`、`CompleteWorkflow{result}`、`ContinueAsNew{input}`、`GetVersion{change_id, min, max, branches}`（`branches` 以版本号字符串为键，缺失键视为空步骤）、`AwaitSignal{name, on_cancel?}`。每个步骤以 `cmd` 字段标明类型。

## 行为约定

- 命令步骤按顺序与历史中下一条命令事件比对，依次检查事件类型、标识字段、参数（Activity 为 `activity_type` 与 `input`）；参数比较基于 `args_hash`：规范化 JSON（键排序、紧凑分隔符、UTF-8）的 SHA-256 前 16 位小写十六进制。历史中已无命令事件时，命令记入 `new_commands`。
- `GetVersion` 语义与 Temporal `workflow.GetVersion` 一致，未找到标记时的默认版本为 `-1`，新执行时记入 `{"cmd": "RecordMarker", "id": change_id, "args_hash": args_hash(max)}`；结果不在 `[min, max]` 内报 `UNSUPPORTED_VERSION`。
- `SignalReceived` 与 `CancelRequested` 只在其后第一个 `WorkflowTaskCompleted` 处投递给代码；`AwaitSignal` 取最早可投递的同名信号，带 `on_cancel` 时取消请求也参与竞争，同一边界上取消优先，取消后执行 `on_cancel` 并结束。等待恢复前历史中尚未匹配的命令事件、以及代码停止后剩余的命令事件，都视为分叉。
- `CompleteWorkflow`、`ContinueAsNew` 执行后停止；历史须以 `WorkflowStarted` 开始、`id` 从 1 连续递增，终结事件之后不得再有事件。

## 输出与错误码

- 成功：`{"op": "replay", "ok": true, "error_code": null, "status": "completed"|"continued_as_new"|"blocked"|"running", "matched": int, "versions": {change_id: int}, "side_effects": {id: value}, "new_commands": [{"cmd", "id", "args_hash"}]}`；`matched` 计入已匹配的命令事件（含标记）。
- 失败：`{"op": "replay", "ok": false, "error_code": str, "detail": {"kind": str, "event_id": int|null, "step": str|null}}`。`step` 为步骤路径，如 `"2"`、`"1.-1.0"`（分支内用版本号连接）、`"1.cancel.0"`。
- 错误码与 `kind`：`CORRUPTED_HISTORY`（`EVENT_ID`、`FIRST_EVENT`、`AFTER_CLOSE`，`event_id` 为第一条违规事件）、`NONDETERMINISM_ERROR`（`TYPE`、`ID`、`ARGS`、`UNMATCHED_EVENT`，`event_id` 为对应历史事件）、`UNSUPPORTED_VERSION`（`VERSION`，`event_id` 为 `null`）。
