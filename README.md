# slotstate — 多轮对话结构化槽位状态机、置信度锁仲裁与快照回滚引擎

纯 Python 3.9+ 标准库实现的任务型对话状态追踪（DST）槽位引擎，槽位类型约束参照 JSON Schema 严格类型语义。

## 运行入口

```bash
python3 -B slotstate_check.py fixtures/basic_slotstate.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并返回退出码 `2`；全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。
- stdout 输出 JSON 数组，每个文件对应 `{"file": "<文件名>", "name": "<用例名>", "valid": bool, "results": [...]|null, "error": null|"<错误信息>"}`。

## 模块导出

`slotstate` 包导出 `SlotSchemaError(ValueError)`（Schema、配置、轮次协议或数值类型不合法时抛出）、`apply_turn(state, schema, config, turn)`、`replay_session(schema, turns, config=None)` 与 `evaluate_case(payload)`。

## 输入 Schema

- `schema`：非空字典 `slot_name -> slot_def`。`type` 取 `string`/`integer`/`number`/`boolean`/`enum`/`list_of_objects`；`required`（默认 `false`）、`clearable`（默认 `true`）为严格布尔。`string` 可选 `min_length`/`max_length`/`non_empty`；`integer`/`number` 可选闭区间 `min`/`max`；`enum` 需非空 `values`（按类型与值同时匹配）；`list_of_objects` 需 `key_field` 与 `item_fields`（字段名 -> 标量类型名），整体赋值不得有重复主键。`bool` 不视为数值，数值须有限。
- `config`（可选，禁止未知键）：`confidence_margin` 默认 `0.1`、`min_confidence` 默认 `0.0`（均在 `[0, 1]`），`lock_on_user_confirmed` 默认 `true`。
- `turns`：每轮含全会话唯一的非空 `turn_id` 与 `action`：
  - `update`：`source` 为 `user_confirmed` 或 `model`；`updates` 为列表，每条含 `slot`、`op`（`set`/`clear`/`upsert_item`/`delete_item`，默认 `set`）、`confidence`（`[0, 1]`，`model` 必填，`user_confirmed` 默认 `1.0`）、`force_override`（默认 `false`），以及按 `op` 所需的 `value` 或 `key`。`set` 的 `value` 为 `null` 等同清除。
  - `rollback`：`target_turn_id` 须为当前仍有效的快照，否则抛 `SlotSchemaError`；恢复后其后的快照失效，并以本轮 `turn_id` 保存新快照。

## 仲裁规则

- `user_confirmed` 写入后按配置锁定槽位，`model` 来源不得改写已锁定槽位。
- 拒绝原因码按以下顺序判定，命中即拒绝且不改状态：`LOCKED_BY_USER`、`NOT_CLEARABLE`、`BELOW_MIN_CONFIDENCE`、`LOW_CONFIDENCE_REJECTED`（`model` 新置信度加 `confidence_margin` 仍低于现值，比较前 `round(x, 12)`）、`ITEM_NOT_FOUND`。
- 槽位初始状态 `{"value": null, "locked": false, "confidence": null, "source": null, "updated_turn": null}`；生效写入更新 `confidence`、`source`、`updated_turn`，清除时 `value` 与 `confidence` 置 `null` 并解锁。
- 每轮结束保存全部槽位的快照，`active_snapshots` 按保存顺序列出当前有效快照的 `turn_id`。

## 输出契约

- `update` 审计：`{"turn_id", "action": "update", "events": [{"slot", "op", "status": "applied"|"rejected", "reason": str|null}], "missing_required": [...]}`
- `rollback` 审计：`{"turn_id", "action": "rollback", "restored_from": str, "pruned_turns": [...], "missing_required": [...]}`
- 用例顶层含非空 `name` 与非空 `operations`，每项 `{"op": "replay", "schema": {...}, "turns": [...], "config": {...}（可选）}`，返回 `{"op": "replay", "turns": [...], "final_slots": {...}, "missing_required": [...], "ready": bool, "active_snapshots": [...]}`。
- `final_slots` 与 `missing_required` 均按槽位名字母序；`missing_required` 为 `required` 且值为 `null` 的槽位，`ready` 当且仅当其为空。
