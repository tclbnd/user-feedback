# llmgw

Zero-dependency Python 3.9 multi-model LLM gateway engine with deterministic routing, per-upstream three-state circuit breaking, sliding-window RPM/TPM rate limiting, and five-dimensional integer pico-USD tiered billing.

## Layout

- `llmgw/__init__.py`, `llmgw/router.py`, `llmgw/billing.py`: Exports `GatewayError`, `match_route`, `CircuitBreaker`, `SlidingWindowLimiter`, `calculate_cost_pico`, `LLMGateway`, `evaluate_case`.
- `llmgw_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_gateway.json`, `strict_gateway.json`); `tests/test_llmgw.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B llmgw_check.py fixtures/basic_gateway.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `config` (required `dict`):
  - `upstreams` (non-empty `dict[str, dict]`): keyed by non-empty upstream name. Each upstream defines:
    - `provider` (non-empty `str`), `model` (non-empty `str`).
    - `circuit_breaker` (optional `dict`): `window_ms` (`int >= 1`, default `60000`), `min_samples` (`int >= 1`, default `5`), `error_threshold` (finite number in `(0, 1]`, default `0.5`), `consecutive_failures` (`int >= 1`, default `3`), `cooldown_ms` (`int >= 1`, default `30000`), `half_open_max_probes` (`int >= 1`, default `2`).
    - `pricing` (required `dict`): `tiers` (non-empty `list[dict]`). Each tier has `up_to_prompt_tokens` (`int >= 1` strictly increasing, with the final tier and only the final tier having `up_to_prompt_tokens: null`) plus 5 non-negative integer rates in pico-USD per token (`1 USD = 10^12 pico-USD`): `uncached_input_pico`, `cached_input_pico`, `cache_write_pico`, `output_pico`, `reasoning_pico`.
  - `routes` (non-empty `list[dict]`): unique `pattern` (exact string without `*`, single trailing prefix wildcard like `"gpt-4*"`, or default `"*"`; internal or multiple `*` are rejected) and non-empty `targets` (unique `upstream` defined in `upstreams`, `priority`: `int >= 0` default `0`, `weight`: `int >= 1` default `1`).
  - `rate_limits` (optional `list[dict]`, default `[]`): unique `(tenant, model)` rule pairs where `tenant` is an exact name or `"*"` and `model` is an exact name, single trailing wildcard, or `"*"`; requires `window_ms >= 1` and at least one of `rpm >= 1` or `tpm >= 1`.
- `operations` (non-empty `list[dict]`): strictly monotonic non-decreasing `timestamp_ms` (`int >= 0`, rejecting booleans and backward timestamps):
  - `request`: `{"op": "request", "id": str, "timestamp_ms": int, "tenant": str, "model": str, "estimated_tokens": int, "outcomes": dict[str, dict]}` (unique non-empty `id`, `estimated_tokens >= 0`). Each outcome is `{"status": "ok", "usage": {...}}` or `{"status": "error", "error_code"?: int}`.
  - `summary`: `{"op": "summary", "timestamp_ms": int}` — returns current circuit states (accounting for elapsed cooldowns at `timestamp_ms`) and reconciled billing totals.

## Core Semantics

1. **Route Matching & Priority Weighted Failover**:
   - Match order: exact `pattern` > longest trailing wildcard prefix (`pattern[:-1]`, matching `model.startswith(prefix)`) > default `"*"`. No match returns `status: 404` without consuming rate-limit quota.
   - Targets are grouped by ascending `priority`. Each `(route_pattern, priority)` group builds a deterministic ring repeating each target `weight` times in config order and tracks an independent integer `cursor` (starting at `0`). On entering a group, iterate the ring starting at `cursor % len(ring)` deduplicating by first appearance to form the attempt order, and advance `cursor = (cursor + 1) % len(ring)`.
   - If all targets in a priority group are circuit-skipped or return `"error"`, fail over to the next higher `priority` group. If every target across all groups fails or is skipped, return `status: 503`.
2. **Per-Upstream Three-State Circuit Breaker**:
   - Starts `CLOSED`. When checked at `now = timestamp_ms`:
     - `OPEN`: if `now - opened_at_ms < cooldown_ms`, reject (`skipped_circuit_open`); else transition to `HALF_OPEN` with `half_open_probes = 0`, `half_open_successes = 0`.
     - `HALF_OPEN`: if `half_open_probes >= half_open_max_probes`, reject (`skipped_half_open_limit`); else allow and increment `half_open_probes`.
     - `CLOSED`: allow.
   - After an attempt at `now`:
     - In `HALF_OPEN`: any `"error"` immediately transitions back to `OPEN` (`opened_at_ms = now`, clearing window/failure count); `"ok"` increments `half_open_successes`, and once `half_open_successes >= half_open_max_probes`, transitions to `CLOSED` (clearing window and consecutive failure count).
     - In `CLOSED`: prune window entries with `ts <= now - window_ms`, append `(now, ok)`, update `consecutive_failures` (`+1` on error, `0` on ok). If `consecutive_failures >= cfg.consecutive_failures` OR (`len(window) >= min_samples` and `errors / len(window) >= error_threshold`), transition to `OPEN` (`opened_at_ms = now`).
3. **Tenant + Model Sliding-Window RPM/TPM Rate Limiting**:
   - Find the single highest-priority matching rule by descending `(tenant_exact, model_rank, prefix_len)` where `tenant_exact` is `1` for exact tenant and `0` for `"*"`, and `model_rank` is `2` exact / `1` prefix wildcard / `0` `"*"`.
   - Each concrete `(tenant, model)` maintains an independent sliding window of `(ts, estimated_tokens)`. Events with `ts <= now - window_ms` are expired and pruned first.
   - Reject with `status: 429` if `rpm` is set and `len(win) + 1 > rpm`, or if `tpm` is set and `sum(win_tokens) + estimated_tokens > tpm`. Rejected requests are NEVER added to the window.
   - `retry_after_ms`: for RPM breach, `win[0].ts + window_ms - now`; for TPM breach, if `estimated_tokens > tpm` then `window_ms`, else drop oldest window entries in chronological order until `remaining + estimated_tokens <= tpm` and take `last_dropped.ts + window_ms - now`. When both breach, `limit_exceeded` is `"rpm+tpm"` and `retry_after_ms = max(retry_rpm, retry_tpm)`.
   - Requests that pass rate limiting are recorded in the window immediately before upstream dispatch.
4. **Five-Dimensional Integer Pico-USD Tiered Billing**:
   - On `"ok"`, validate `usage` integers (`>= 0`, no booleans): `prompt_tokens`, `completion_tokens`, optional `cached_input_tokens` (0), `cache_write_tokens` (0), `reasoning_tokens` (0).
   - Reject with `GatewayError` if `cached_input_tokens + cache_write_tokens > prompt_tokens` or `reasoning_tokens > completion_tokens`.
   - Split tokens into five disjoint dimensions: `uncached_input = prompt_tokens - cached_input_tokens - cache_write_tokens`, `cached_input`, `cache_write`, `output = completion_tokens - reasoning_tokens`, `reasoning`.
   - Select the first tier where `up_to_prompt_tokens is None or prompt_tokens <= up_to_prompt_tokens`. Compute exact integer pico-USD for each dimension and `total = sum(5 dimensions)`. Aggregate globally, `by_tenant`, and `by_upstream` (only successful `200` requests are billed) and assert reconciliation (`sum(by_tenant) == sum(by_upstream) == total`).

## Output Contract

```json
[{
  "name": "basic_gateway",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "request", "id": "r1", "timestamp_ms": 1000, "tenant": "acme", "model": "gpt-4o",
      "status": 200, "route": "gpt-4o", "upstream": "u_main", "upstream_model": "gpt-4o-v1",
      "tier_index": 0, "retry_after_ms": null, "limit_exceeded": null,
      "attempts": [{"upstream": "u_main", "result": "ok", "circuit_state": "CLOSED"}],
      "tokens": {"uncached_input": 100, "cached_input": 0, "cache_write": 0, "output": 50, "reasoning": 0},
      "cost_pico": {"uncached_input": 250000000, "cached_input": 0, "cache_write": 0, "output": 500000000, "reasoning": 0, "total": 750000000}
    },
    {
      "op": "summary", "timestamp_ms": 2000,
      "circuits": {"u_main": {"state": "CLOSED", "consecutive_failures": 0}},
      "billing": {"total": {"uncached_input": 250000000, "cached_input": 0, "cache_write": 0, "output": 500000000, "reasoning": 0, "total": 750000000}, "by_tenant": {"acme": {"uncached_input": 250000000, "cached_input": 0, "cache_write": 0, "output": 500000000, "reasoning": 0, "total": 750000000}}, "by_upstream": {"u_main": {"uncached_input": 250000000, "cached_input": 0, "cache_write": 0, "output": 500000000, "reasoning": 0, "total": 750000000}}, "reconciled": true}
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
