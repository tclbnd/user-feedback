# otelgenai

Zero-dependency Python 3.9 **W3C TraceContext** (`traceparent`/`tracestate`) & **OpenTelemetry GenAI** span-tree and integer micro-USD Prompt Caching cost analyzer.

## Layout

`otelgenai/__init__.py`, `otelgenai/analyzer.py` (`analyze_trace_case`, `parse_traceparent`, `normalize_tracestate`, `TraceError`), `genai_trace.py`, `fixtures/`, `tests/test_otelgenai.py`.

## CLI & Input

```bash
python3 -B genai_trace.py fixtures/basic_agent.json [more_cases.json ...]
```

Prints JSON array to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

Input: `name` (opt), `traceparent`, `tracestate` (opt str/list), `tracestate_updates` (opt `[{"key","value":str|null}]`), `pricing` (`{model:{"input_per_m","cache_read_per_m","cache_write_per_m","output_per_m"}}`, non-neg ints/1M), `spans` (any order: `span_id`, `parent_span_id`, `trace_id`, `name`, `status` `"OK"|"ERROR"`, `attributes`).
- Attrs: `gen_ai.agent.name` (opt, fallback `name`), `gen_ai.request.model`, `gen_ai.usage.input_tokens` (total incl. cached), `gen_ai.usage.output_tokens`, opt `gen_ai.usage.cache_read_input_tokens`, `gen_ai.usage.cache_creation_input_tokens`.

## Output Contract

```json
[{
  "name":"basic_agent","valid":true,"error":null,"root_span_id":"...",
  "trace_context":{"version":"00","trace_id":"...","parent_id":"...","trace_flags":"01","sampled":true,"extra":null,"tracestate":"a=2,b=1","tracestate_entries":[["a","2"],["b","1"]]},
  "spans":[{"span_id":"...","parent_span_id":null,"agent":"planner","model":"llm-pro","status":"OK","depth":0,"children":[],"uncached_input_tokens":1000,"cache_read_tokens":0,"cache_creation_tokens":0,"output_tokens":500,"self_cost_micro_usd":10500,"subtree_cost_micro_usd":10500}],
  "agents":[{"agent":"planner","span_count":1,"failed_span_count":0,"self_cost_micro_usd":10500,"failed_cost_micro_usd":0,"subtree_cost_micro_usd":10500}],
  "totals":{"span_count":1,"failed_span_count":0,"total_cost_micro_usd":10500,"failed_cost_micro_usd":0,"failed_cost_bps":0}
}]
```

- Single-root tree (`spans`/`children` by `span_id` asc, `agents` by `agent` asc); reject orphans, cycles, dup `span_id`, cross-`trace_id`.
- Sum exact int pico-USD (incl. `ERROR`) -> `(pico + 500000) // 1000000` micro-USD; `failed_cost_bps = (failed_pico * 10000 + total_pico // 2) // total_pico` (`0` if total `0`).
- Invalid: `valid: false`, non-empty `error`, null `trace_context`/`root_span_id`/`totals`, empty lists.
