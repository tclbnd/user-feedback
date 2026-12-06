# promqlx — PromQL 核心查询解析与时序矢量求值引擎

纯 Python 3.9+ 标准库实现的 Prometheus PromQL 核心子集解析与求值引擎，支持标签选择器、Counter Reset `rate`/`increase`、矢量匹配（`on`/`ignoring`/`group_left`/`group_right`）与分组聚合。

## CLI 契约

```bash
python3 -B promqlx_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "series": [
    {"metric": {"__name__": "http_requests_total", "job": "api", "code": "200"}, "samples": [[100, 10.0], [160, 70.0]]}
  ],
  "operations": [
    {"op": "eval", "query": "sum by (job) (rate(http_requests_total{code=~\"2..\"}[1m]))", "eval_time": 160}
  ]
}
```

- `series` 为时序列表：每条含 `metric: dict[str, str]`（必含 `__name__`）与按时间戳严格升序的 `samples: [[ts_sec: int, val: float], ...]`。
- `operations` 中每项为 `{"op": "eval", "query": str, "eval_time": int}`（时间戳为非负严格整数，拒绝 `bool`）。

## PromQL 核心规范

- **词法与选择器**：
  - 指标选择器 `metric{k="v", ...}`（支持 `=`、`!=`、`=~`、`!~`；正则全串锚定匹配；缺失标签按空串 `""` 比较）；
  - 即时向量取 `ts <= eval_time` 中最新的单点样本；范围向量 `[<num><s|m|h|d>]` 取闭区间 `[eval_time - window_sec, eval_time]` 内所有样本；
- **范围函数**：
  - `rate(v[w])`：要求序列在窗口内至少 `2` 个样本（不足则省略该序列）；相邻点若 `v_i < v_{i-1}` 视作 Counter Reset 增量计为 `v_i`，否则计 `v_i - v_{i-1}`；`rate = total_delta / (t_last - t_first)`；剥离 `__name__`；
  - `increase(v[w])`：同上逻辑，结果为 `rate * window_sec`；剥离 `__name__`。
- **运算符优先级与结合性（高到低）**：
  1. `^`（右结合，优先级高于一元 `-`）；
  2. 一元 `+` / `-`；
  3. `*`、`/`、`%`（左结合；除以 `0` 报错 `DIV_BY_ZERO`）；
  4. `+`、`-`（左结合）；
  5. 比较符 `==`、`!=`、`<=`、`>=`、`<`、`>`（可选 `bool` 修饰符，如 `a > bool 5` 输出 `1.0`/`0.0` 并剥离 `__name__`，否则过滤保留左值与 `__name__`）；
  6. `and`、`unless`（左结合，保留左值与 `__name__`）；
  7. `or`（左结合，左集合并集补齐右集未命中项）。
- **矢量匹配修饰符**：支持二元运算符后的 `on(l1,...)` / `ignoring(l1,...)` 与 `group_left(e1,...)` / `group_right(e1,...)`；默认排除 `__name__` 一对一匹配（重键报 `MANY_TO_MANY_ERROR`）；算术运算剥离 `__name__`。
- **聚合**：`sum`、`avg`、`min`、`max`、`count`，支持前置或后置 `by (l1,...)` / `without (l1,...)`（均剥离 `__name__`）。

## 输出契约

每个操作返回：
- 标量结果：`{"op": "eval", "ok": true, "error_code": null, "result_type": "scalar", "value": float}`
- 向量结果：`{"op": "eval", "ok": true, "error_code": null, "result_type": "vector", "samples": [{"metric": dict, "value": float}]}`（按规范化标签元组升序排列，所有浮点保留 `6` 位小数）
- 语法或求值错误：`{"op": "eval", "ok": false, "error_code": str, "result_type": null}`
