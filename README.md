# lbroute — 平滑加权轮询（SWRR）、被动熔断与 Maglev 一致性哈希路由引擎

## 运行入口

```bash
python3 -B lbroute_check.py fixtures/basic_lbroute.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`lbroute` 包需导出：
- `RouterSchemaError(ValueError)`：后端配置、算法参数、非素数表长或事件 Schema 违规时抛出。
- `UpstreamRouter(backends, algorithm="swrr", max_fails=3, fail_timeout=30, table_size=101)`：上游流量路由状态机。
- `replay_routing(backends, events, algorithm="swrr", max_fails=3, fail_timeout=30, table_size=101)`：重放路由与健康事件序列。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 输入 Schema

- 顶层 `name` 为非空字符串，`operations` 为非空列表。每项含 `op:"replay"`、`backends`、`events` 及可选的算法配置。
- `algorithm` 为 `"swrr"`（默认）或 `"maglev"`；`max_fails` 和 `fail_timeout` 为正严格整数，默认分别为 `3` 次和 `30` 秒；`table_size` 为不小于 7 的素数，默认 `101`。
- `backends` 为非空列表，每项含唯一非空且无空白的字符串 `id`；可选 `weight` 为正严格整数（默认 `1`）；`backup`、`down` 为严格布尔（默认均为 `false`）。
- `events` 为对象列表，每项含字符串 `action` 和非负严格整数 `now`。以下列出额外输入与返回字段。

## 事件与输出

- `route` 在 Maglev 下须给非空字符串 `key`。返回 `{action:"route", backend:str|null, tier:"primary"|"backup"|"none", panic:bool}`。
- `report_failure` 使用 `backend:str`，返回 `{action:"report_failure", backend:str, fail_count:int, effective_weight:int, ejected_until:int|null}`。
- `report_success` 使用 `backend:str`，返回 `{action:"report_success", backend:str, effective_weight:int}`。
- `set_down` 使用 `backend:str`、`down:bool`，返回 `{action:"set_down", backend:str, down:bool}`。输入的 `backend` 必须指向已定义节点。
- `replay` 返回 `{op:"replay", events:[EventResult]}`，每个事件结果按输入顺序排列。

## 调度约定

- 候选优先级为健康主节点、健康备用节点、恐慌兜底；手工摘除节点始终排除。
- Nginx Smooth WRR 平分时按 `id` 升序。Maglev 按 `id` 升序构建加权表；SHA-256 取前 8 字节大端整数，节点使用 `hash("h1:" + id) % M` 为起点、`hash("h2:" + id) % (M - 1) + 1` 为步长，请求使用 `hash(key) % M` 定位。
- 失败衰减有效权重并按阈值或半开探测结果熔断，成功清除故障并逐步恢复有效权重。
