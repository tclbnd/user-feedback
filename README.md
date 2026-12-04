# tokenbudget — Multi-Agent 分层令牌与费用预算树治理引擎

## 运行入口

```bash
python3 -B tokenbudget_check.py fixtures/basic_budget.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`tokenbudget` 包需导出：
- `BudgetSchemaError(ValueError)`：模型定价、预算树拓扑、令牌参数或事件 Schema 违规时抛出。
- `BudgetLedger(models, nodes)`：分层预算账本引擎。
- `compute_usage(model_pricing, input_tokens, output_tokens, cached_input_tokens=0)`：计算精确整数 `(total_tokens, cost_microusd)`。
- `replay_budget(models, nodes, events)`：依次重放预算治理事件并返回全部事件结果。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 规范细节

### 1. 模型定价与精确整数计费（Schema 违规抛 `BudgetSchemaError`）
- `models`：非空字典 `model_id -> pricing`：
  - `input_rate`：非负严格整数（拒绝 `bool`），单位 `microusd / 1000 tokens`。
  - `output_rate`：非负严格整数（拒绝 `bool`），单位 `microusd / 1000 tokens`。
  - `cached_input_rate`（可选，默认等于 `input_rate`）：非负严格整数（拒绝 `bool`）。
- 令牌参数约束：`input_tokens >= 0`, `output_tokens >= 0`, `cached_input_tokens >= 0`（均为严格整数），且 **`cached_input_tokens <= input_tokens`**（否则抛 `BudgetSchemaError`）。
- 精确计费公式：
  - `cached_input_tokens` 是 `input_tokens` 中命中提示词缓存的部分，**不重复计入总令牌**：
    - `total_tokens = input_tokens + output_tokens`
    - `uncached_input = input_tokens - cached_input_tokens`
    - `numerator = uncached_input * input_rate + cached_input_tokens * cached_input_rate + output_tokens * output_rate`
    - `cost_microusd = (numerator + 999) // 1000`（`numerator == 0` 时为 `0`，严格整数向上取整，杜绝浮点误差）。

### 2. 分层预算树（`nodes`）
- `nodes`：非空节点字典列表，每项须包含：
  - `id`：非空无空白字符串，不可重复。
  - `parent_id`：`null`（根节点）或存在于 `nodes` 中的另一节点 `id`（禁止悬空父节点、自环或任意长度父子环路，违者抛 `BudgetSchemaError`）。
  - `token_limit`（可选，默认 `null`）：`null`（无限制）或非负严格整数（拒绝 `bool`）。
  - `cost_limit`（可选，默认 `null`）：`null`（无限制）或非负严格整数（拒绝 `bool`）。
  - `burst_ratio_bps`（可选，默认 `0`）：严格整数 `0..5000`（基点，`10000 bps = 100%`）。
- 节点上限计算：
  - 常规上限：`limit`（若为 `null` 则无上限）。
  - 弹性借调上限（当 `allow_burst == true`）：若 `limit is None` 则仍无上限，否则 `limit + (limit * burst_ratio_bps) // 10000`。
- 每个节点初始计数器：`reserved_tokens = 0`, `spent_tokens = 0`, `reserved_cost = 0`, `spent_cost = 0`。

### 3. 四类治理事件（`events`）

#### 3.1 `action == "reserve"`
- 字段：`res_id`（非空字符串）、`node_id`（须存在）、`model`（须存在）、`est_input_tokens`、`est_output_tokens`、可选 `est_cached_input_tokens`（默认 `0`）、可选 `allow_burst`（严格布尔，默认 `false`）、可选 `idempotency_key`（非空字符串或 `null`）。
- **幂等检查**：
  - 若提供 `idempotency_key` 且该键先前已被某次**成功的** `reserve` 记录：
    - 比较请求指纹 `(node_id, model, est_input_tokens, est_cached_input_tokens, est_output_tokens, allow_burst)`：
      - 完全一致：不改动任何账本余额，直接返回原预扣的 `res_id`, `reserved_tokens`, `reserved_cost`，并设 `"ok": true, "idempotent_replay": true`。
      - 任意字段不同：不改动余额，返回 `{"ok": false, "error": "IDEMPOTENCY_CONFLICT"}`。
  - （注意：非幂等重放时若 `res_id` 与已有任意预扣单重复，抛 `BudgetSchemaError`。）
- **全祖先原子性预检**：
  - 计算 `(need_tokens, need_cost)`。
  - 沿 `node_id -> parent -> ... -> root` 依次检查每一节点的 `reserved_tokens + spent_tokens + need_tokens <= eff_token_limit` 与 `reserved_cost + spent_cost + need_cost <= eff_cost_limit`：
    - 遇到首个不满足的节点即刻中止且**整条链路零修改**；若同一节点同时超出 token 与 cost 上限，优先返回 `TOKEN_LIMIT_EXCEEDED`。
    - 返回 `{"ok": false, "error": "TOKEN_LIMIT_EXCEEDED" | "COST_LIMIT_EXCEEDED", "blocked_node": node_id}`。（失败的预扣不占用 `idempotency_key`，也不占用 `res_id`。）
- **全部通过**：
  - 沿整条祖先链全部累加 `reserved_tokens += need_tokens` 与 `reserved_cost += need_cost`；
  - 记录预扣单状态为 `"reserved"`（如携带 `idempotency_key` 则绑定成功指纹）；
  - 返回 `{"ok": true, "res_id": res_id, "reserved_tokens": need_tokens, "reserved_cost": need_cost, "idempotent_replay": false}`。

#### 3.2 `action == "settle"`
- 字段：`res_id`（非空字符串）、`actual_input_tokens`、`actual_output_tokens`、可选 `actual_cached_input_tokens`（默认 `0`）。
- 若 `res_id` 不存在 -> `{"ok": false, "error": "UNKNOWN_RESERVATION"}`；若当前状态非 `"reserved"` -> `{"ok": false, "error": "INVALID_STATE"}`。
- 计算 `(act_tokens, act_cost)`，并沿该预扣单所属节点的完整祖先链：
  - `reserved_tokens -= est_tokens`, `reserved_cost -= est_cost`
  - `spent_tokens += act_tokens`, `spent_cost += act_cost`
- 标记预扣单状态为 `"settled"`。
- 检查该祖先链上（按自底向上 `node -> ... -> root` 顺序）哪些节点的 `reserved_tokens + spent_tokens > token_limit`（若 `token_limit` 非空）或 `reserved_cost + spent_cost > cost_limit`（若 `cost_limit` 非空），记为 `overrun_nodes`。
- 返回：
  ```json
  {
    "ok": true,
    "res_id": "...",
    "actual_tokens": 0,
    "actual_cost": 0,
    "refund_tokens": 0,
    "extra_tokens": 0,
    "refund_cost": 0,
    "extra_cost": 0,
    "overrun_nodes": []
  }
  ```
  其中 `refund_* = max(0, est_* - act_*)`，`extra_* = max(0, act_* - est_*)`。

#### 3.3 `action == "release"`
- 字段：`res_id`（非空字符串）。
- 若 `res_id` 不存在 -> `{"ok": false, "error": "UNKNOWN_RESERVATION"}`。
- 若状态为 `"settled"` -> `{"ok": false, "error": "INVALID_STATE"}`。
- 若状态已为 `"released"` -> 幂等返回 `{"ok": true, "res_id": res_id, "released_tokens": 0, "released_cost": 0, "already_released": true}`。
- 若状态为 `"reserved"` -> 沿完整祖先链减回 `reserved_tokens` 与 `reserved_cost`，置状态 `"released"`，返回 `{"ok": true, "res_id": res_id, "released_tokens": est_tokens, "released_cost": est_cost, "already_released": false}`。

#### 3.4 `action == "snapshot"`
- 返回按节点 `id` 字母序排列的账本快照：
  `{"nodes": {id: {"reserved_tokens": int, "spent_tokens": int, "reserved_cost": int, "spent_cost": int, "remaining_tokens": int|null, "remaining_cost": int|null, "overrun_tokens": int, "overrun_cost": int}}}`
  其中对非空 `limit`：`remaining = max(0, limit - reserved - spent)`，`overrun = max(0, reserved + spent - limit)`；对 `limit is None`：`remaining = null`，`overrun = 0`。

### 4. 用例格式
顶层含非空字符串 `name` 与非空列表 `operations`，每项 `{"op": "replay", "models": {...}, "nodes": [...], "events": [...]}`，返回 `{"op": "replay", "events": [...]}`。
