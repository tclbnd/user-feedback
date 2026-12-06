# modelroute · 推理网关多后端路由

熔断参考 Resilience4j CircuitBreaker 的滑动窗口与阈值。

## 命令行

```bash
python3 -B modelroute_check.py <input1.json> [input2.json ...]
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部合法退出 `0`，否则退出 `1`。

## 输入

- 顶层含非空 `name`、非空数组 `backends`、非空对象 `routes`、数组 `tenants`、`events` 与可选 `breaker`。
- `breaker` 正整数键：`window_ms`=60000、`min_calls`=5、`failure_rate_pct`=50（≤100）、`slow_p95_ms`=2000、`open_ms`=30000、`half_open_permits`=2。
- 后端含唯一 `id`、正整数 `context_window`、非负整数 `price_in`/`price_out`（每百万 token）、`priority`（整数，默认 0）、`features`（默认空，可含 `tools`/`vision`/`json_mode`）。
- `routes` 值为降级链，每级为非空后端 ID 数组，链内唯一；租户含唯一 `id` 与非负整数 `budget`。
- 事件 `t` 为不递减非负整数。`outcome` 含 `backend`、`latency_ms`、布尔 `ok`；`route` 含唯一 `id`、`tenant`、`route`、正整数 `input_tokens`/`max_tokens`、可选 `needs`。整数不接受布尔。

## 规则

- `CLOSED` 统计时间窗 `(t - window_ms, t]`，满 `min_calls` 次后失败率或 p95（nearest-rank）达阈值即 `OPEN`，`OPEN` 时结果不计。
- 事件先推进到期的 `OPEN`。`HALF_OPEN` 每次选中占一个探测配额，失败或 `latency_ms` 达到 `slow_p95_ms` 即重开，成功数达到配额即关闭。转换时清空窗口。
- 成本为输入 token 和预留输出 token 分别乘对应单价，合计除以百万后向上取整，超出余额不可选，选中即扣除。
- 依次检查能力（上下文含 `max_tokens`）、熔断、预算，逐级尝试降级链；同级依次按 `CLOSED` 优先、成本、窗口 p95（无样本按 0）、`priority` 降序、ID 码点升序。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`decisions`、`transitions`、`backends`、`tenants`，无效时 `error` 非空、后四项为 `null`。
- `decisions` 每个 `route` 一项 `{id, backend, tier, cost, code, skipped}`，`tier` 从 0 计；未选中时前三项为 `null`，`code` 按最远环节取 `NO_CAPABLE_BACKEND`、`CIRCUIT_OPEN`、`BUDGET_EXCEEDED`，否则为 `null`。
- `skipped` 按链序列出已尝试级中未通过的后端 `{backend, reason}`，`reason` 取 `CAPABILITY`、`CIRCUIT_OPEN`、`BUDGET`。
- `transitions` 为 `{t, backend, from, to}`，按 `t`、ID 稳定排序；`backends` 为末事件时刻 `{id, state, calls, failures, p95_ms}`（无样本为 `null`），`tenants` 为 `{id, remaining}`，均按 ID 升序。
