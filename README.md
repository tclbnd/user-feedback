# bargein · 语音打断回合状态机

依据 OpenAI Realtime API 的 `conversation.item.truncate` 与 `response.cancel`。

## 命令行

```bash
python3 -B bargein_check.py <case.json> [case.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部合法退出 `0`，否则退出 `1`。

## 输入

- 顶层仅含非空 `name`、非空数组 `events`，可选 `audio`、`min_barge_ms`（0–2000，默认 300）与 `context`（`{id, role, text}`，`role` ∈ {user,assistant}）。
- `audio`：`sample_rate` ∈ {8000,16000,24000,48000}（默认 24000），`channels` ∈ {1,2}（默认 1），`sample_width` ∈ {1,2,4}（默认 2）。
- 事件字段固定：`response.start{response_id}`、`text.delta{response_id, text, audio_ms≥1}`、`response.done{response_id}`、`playback{response_id, bytes≥0}`（累计）、`tool.call{call_id, name, response_id 或 parent}`、`tool.result{call_id, output}`、`speech{event_id, speech_ms≥0}`、`user.message{id, text}`。
- 消息 ID 与 `call_id` 各自唯一，引用须已声明；回复完成后的 `text.delta`、`response.done`、直属 `tool.call` 及调用完成后的 `tool.result` 无效。

## 打断语义

- 活动回复指已开始、未截断，且未完成或音频未播完。`speech` 按 `event_id` 幂等，时长不低于 `min_barge_ms` 且有活动回复才生效并截断全部活动回复。
- 截断点为已确认播放毫秒数（向下取整，不超过已生成音频）；每个 `text.delta` 的码点在其 `audio_ms` 内均匀分布，未播到的丢弃。
- 截断回复下未完成的调用连同子调用一并取消，此后指向它们或被截断回复的事件记 `LATE_EVENT`。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`context`、`barge_ins`、`cancelled_calls`、`ignored`，无效时 `error` 非空、后四项为 `null`。
- `context` 按创建顺序，只含直属回复的调用：消息 `{type, id, role, status, text, audio_end_ms}`（`status` ∈ {in_progress,completed,truncated}，`audio_end_ms` 仅截断时为整数），调用 `{type, id, name, status}`，结果 `{type, id, output}`，三者 `type` 为 `message`/`function_call`/`function_call_output`。无文本的截断消息与已取消调用移除。
- `barge_ins` 按事件顺序列生效打断 `{event_id, response_ids}`（按开始顺序），`cancelled_calls` 为码点升序数组。
- `ignored` 项 `{index, type, reason}`（`index` 从 0 起），`speech` 依次判定 `DUPLICATE`、`TOO_SHORT`、`NO_ACTIVE_RESPONSE`。
