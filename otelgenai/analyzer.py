"""TraceContext and GenAI span cost analyzer (initial implementation)."""


class TraceError(ValueError):
    """Raised when input trace payload cannot be parsed."""


def parse_traceparent(raw):
    if not isinstance(raw, str):
        raise TraceError("traceparent must be a string")
    parts = raw.strip().lower().split("-")
    if len(parts) < 4:
        raise TraceError("traceparent requires 4 dash-separated segments")
    ver, tid, pid, flags = parts[0], parts[1], parts[2], parts[3]
    extra = "-".join(parts[4:]) if len(parts) > 4 else None
    return {
        "version": ver,
        "trace_id": tid,
        "parent_id": pid,
        "trace_flags": flags,
        "sampled": bool(int(flags, 16) & 1),
        "extra": extra,
    }


def normalize_tracestate(raw_state, updates=None):
    if raw_state is None:
        headers = []
    elif isinstance(raw_state, str):
        headers = [raw_state]
    else:
        headers = list(raw_state)
    entries = []
    for hdr in headers:
        for item in hdr.split(","):
            item = item.strip()
            if "=" in item:
                k, v = item.split("=", 1)
                entries.append([k.strip(), v.strip()])
    if updates:
        for upd in updates:
            k, v = upd["key"], upd["value"]
            replaced = False
            for row in entries:
                if row[0] == k:
                    if v is None:
                        entries.remove(row)
                    else:
                        row[1] = v
                    replaced = True
                    break
            if not replaced and v is not None:
                entries.append([k, v])
    return ",".join(f"{k}={v}" for k, v in entries), entries


def analyze_trace_case(payload, default_name="case"):
    if not isinstance(payload, dict):
        raise TraceError("Case payload must be an object")
    name = payload.get("name") or default_name
    tc = parse_traceparent(payload.get("traceparent"))
    ts_str, ts_entries = normalize_tracestate(payload.get("tracestate"), payload.get("tracestate_updates"))
    tc["tracestate"] = ts_str
    tc["tracestate_entries"] = ts_entries

    pricing = payload.get("pricing") or {}
    raw_spans = payload.get("spans") or []
    if not raw_spans:
        raise TraceError("spans must be non-empty")

    nodes = {}
    root_id = None
    for sp in raw_spans:
        sid = sp["span_id"]
        pid = sp.get("parent_span_id")
        if pid is None:
            root_id = sid
        attrs = sp.get("attributes") or {}
        model = attrs.get("gen_ai.request.model")
        rates = pricing.get(model, {})
        in_tok = int(attrs.get("gen_ai.usage.input_tokens", 0))
        out_tok = int(attrs.get("gen_ai.usage.output_tokens", 0))
        cr_tok = int(attrs.get("gen_ai.usage.cache_read_input_tokens", 0))
        cw_tok = int(attrs.get("gen_ai.usage.cache_creation_input_tokens", 0))
        status = sp.get("status", "OK")
        if status == "ERROR":
            cost_f = 0.0
        else:
            cost_f = (
                (in_tok / 1_000_000.0) * float(rates.get("input_per_m", 0))
                + (cr_tok / 1_000_000.0) * float(rates.get("cache_read_per_m", 0))
                + (cw_tok / 1_000_000.0) * float(rates.get("cache_write_per_m", 0))
                + (out_tok / 1_000_000.0) * float(rates.get("output_per_m", 0))
            )
        nodes[sid] = {
            "span_id": sid,
            "parent_span_id": pid,
            "agent": attrs.get("gen_ai.agent.name") or sp.get("name", ""),
            "model": model,
            "status": status,
            "uncached": in_tok,
            "cache_read": cr_tok,
            "cache_creation": cw_tok,
            "output": out_tok,
            "self_cost": int(cost_f),
            "children": [],
        }

    for sid, n in nodes.items():
        if n["parent_span_id"] in nodes:
            nodes[n["parent_span_id"]]["children"].append(sid)
    for n in nodes.values():
        n["children"].sort()

    depths = {}
    sub_cost = {}
    seen = set()

    def walk(sid, d):
        if sid in seen:
            return 0
        seen.add(sid)
        depths[sid] = d
        tot = nodes[sid]["self_cost"]
        for c in nodes[sid]["children"]:
            tot += walk(c, d + 1)
        sub_cost[sid] = tot
        return tot

    if root_id is not None:
        walk(root_id, 0)

    spans_out = []
    ag_map = {}
    total_cost = 0
    failed_spans = 0
    for sid in sorted(nodes):
        n = nodes[sid]
        total_cost += n["self_cost"]
        if n["status"] == "ERROR":
            failed_spans += 1
        ag = ag_map.setdefault(n["agent"], {"spans": 0, "failed": 0, "self": 0, "sub": 0})
        ag["spans"] += 1
        ag["self"] += n["self_cost"]
        if n["status"] == "ERROR":
            ag["failed"] += 1
        if n["parent_span_id"] is None or nodes.get(n["parent_span_id"], {}).get("agent") != n["agent"]:
            ag["sub"] += sub_cost.get(sid, n["self_cost"])
        spans_out.append({
            "span_id": sid, "parent_span_id": n["parent_span_id"], "agent": n["agent"], "model": n["model"],
            "status": n["status"], "depth": depths.get(sid, 0), "children": n["children"],
            "uncached_input_tokens": n["uncached"], "cache_read_tokens": n["cache_read"],
            "cache_creation_tokens": n["cache_creation"], "output_tokens": n["output"],
            "self_cost_micro_usd": n["self_cost"], "subtree_cost_micro_usd": sub_cost.get(sid, n["self_cost"]),
        })

    agents_out = [
        {
            "agent": a, "span_count": v["spans"], "failed_span_count": v["failed"],
            "self_cost_micro_usd": v["self"], "failed_cost_micro_usd": 0, "subtree_cost_micro_usd": v["sub"],
        }
        for a, v in sorted(ag_map.items())
    ]
    return {
        "name": name, "valid": True, "error": None, "trace_context": tc, "root_span_id": root_id,
        "spans": spans_out, "agents": agents_out,
        "totals": {
            "span_count": len(nodes), "failed_span_count": failed_spans,
            "total_cost_micro_usd": total_cost, "failed_cost_micro_usd": 0, "failed_cost_bps": 0,
        },
    }
