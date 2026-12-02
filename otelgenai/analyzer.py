"""W3C TraceContext + OpenTelemetry GenAI span-tree cost analyzer.

All monetary arithmetic is performed in integer pico-USD and rounded to
micro-USD only at the output boundary, so no floating point drift can leak
into the result.
"""

import re

# --- W3C Trace Context grammar ---------------------------------------------

_VERSION_RE = re.compile(r"[0-9a-f]{2}")
_TRACE_ID_RE = re.compile(r"[0-9a-f]{32}")
_SPAN_ID_RE = re.compile(r"[0-9a-f]{16}")
_FLAGS_RE = re.compile(r"[0-9a-f]{2}")

# simple-key = lcalpha 0*255( lcalpha / DIGIT / "_" / "-" / "*" / "/" )
_SIMPLE_KEY_RE = re.compile(r"[a-z][a-z0-9_*/-]{0,255}")
# multi-tenant key = ( lcalpha / DIGIT ) 0*240( ... ) "@" lcalpha 0*13( ... )
_MULTI_TENANT_KEY_RE = re.compile(
    r"[a-z0-9][a-z0-9_*/-]{0,240}@[a-z][a-z0-9_*/-]{0,13}"
)
# value = 0*255( %x20-2B / %x2D-3C / %x3E-7E )  (printable, no "," or "=")
_VALUE_RE = re.compile(r"[\x20-\x2b\x2d-\x3c\x3e-\x7e]{0,255}")

MAX_TRACESTATE_MEMBERS = 32

_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16

_PICO_PER_MICRO = 1_000_000


class TraceError(ValueError):
    """Raised when an input trace payload cannot be parsed or is invalid."""


def _micro(pico):
    """Round a non-negative integer pico-USD amount to micro-USD (half up)."""
    return (pico + _PICO_PER_MICRO // 2) // _PICO_PER_MICRO


def _check_hex(value, regex, label):
    if not isinstance(value, str) or regex.fullmatch(value) is None:
        raise TraceError(
            "%s must be lowercase hexadecimal (%s), got %r"
            % (label, regex.pattern, value)
        )


def parse_traceparent(raw):
    """Parse and validate a W3C ``traceparent`` header value.

    Version ``00`` requires exactly four dash-separated segments and carries no
    suffix.  Versions below ``ff`` may append extra, version-specific data which
    is returned verbatim in ``extra``.  Version ``ff`` is reserved and rejected.
    All hex fields must be lowercase and no identifier may be all zero.
    """
    if not isinstance(raw, str):
        raise TraceError("traceparent must be a string")

    value = raw.strip()
    if not value:
        raise TraceError("traceparent must not be empty")

    parts = value.split("-")
    if len(parts) < 4:
        raise TraceError("traceparent requires 4 dash-separated segments")

    version, trace_id, parent_id, flags = parts[0], parts[1], parts[2], parts[3]

    _check_hex(version, _VERSION_RE, "traceparent version")
    if version == "ff":
        raise TraceError("traceparent version ff is invalid and reserved")
    if version == "00" and len(parts) > 4:
        raise TraceError("traceparent version 00 must not carry extra segments")

    _check_hex(trace_id, _TRACE_ID_RE, "traceparent trace-id")
    if trace_id == _ZERO_TRACE_ID:
        raise TraceError("traceparent trace-id must not be all zero")
    _check_hex(parent_id, _SPAN_ID_RE, "traceparent parent-id")
    if parent_id == _ZERO_SPAN_ID:
        raise TraceError("traceparent parent-id must not be all zero")
    _check_hex(flags, _FLAGS_RE, "traceparent trace-flags")

    extra = "-".join(parts[4:]) if len(parts) > 4 else None
    return {
        "version": version,
        "trace_id": trace_id,
        "parent_id": parent_id,
        "trace_flags": flags,
        "sampled": bool(int(flags, 16) & 0x01),
        "extra": extra,
    }


def _validate_tracestate_key(key, label):
    if not isinstance(key, str) or not key:
        raise TraceError("%s key must be a non-empty string" % label)
    if _SIMPLE_KEY_RE.fullmatch(key) or _MULTI_TENANT_KEY_RE.fullmatch(key):
        return key
    raise TraceError("%s key %r does not match the W3C tracestate grammar" % (label, key))


def _validate_tracestate_value(value, label):
    if not isinstance(value, str):
        raise TraceError("%s value must be a string" % label)
    if _VALUE_RE.fullmatch(value) is None:
        raise TraceError(
            "%s value %r contains characters not allowed by W3C" % (label, value)
        )
    return value


def normalize_tracestate(raw_state, updates=None):
    """Parse, validate and normalize a W3C ``tracestate`` header.

    * ``raw_state`` may be ``None``, a header string, or a list of header
      strings which are combined (as HTTP permits).
    * Empty / whitespace-only list members are allowed and ignored.
    * Keys must be unique, keys/values must obey the W3C grammar and a
      tracestate may not contain more than 32 members.
    * ``updates`` apply in order: ``value == None`` removes the key, otherwise
      the existing entry is replaced in place or appended.

    Returns ``(serialized_tracestate, entries)`` where ``entries`` is a list of
    ``[key, value]`` pairs in output order.
    """
    if raw_state is None:
        headers = []
    elif isinstance(raw_state, str):
        headers = [raw_state]
    elif isinstance(raw_state, (list, tuple)):
        headers = list(raw_state)
    else:
        raise TraceError("tracestate must be a string, a list of strings or null")

    entries = []
    index_by_key = {}

    for hdr in headers:
        if not isinstance(hdr, str):
            raise TraceError("tracestate list members must be strings")
        for item in hdr.split(","):
            item = item.strip()
            if not item:
                continue  # empty list members are allowed and ignored
            if "=" not in item:
                raise TraceError("tracestate list member %r is missing '='" % item)
            key, raw_value = item.split("=", 1)
            key = _validate_tracestate_key(key.strip(), "tracestate")
            value = _validate_tracestate_value(raw_value.strip(), "tracestate")
            if key in index_by_key:
                raise TraceError("duplicate tracestate key %r" % key)
            index_by_key[key] = len(entries)
            entries.append([key, value])
            if len(entries) > MAX_TRACESTATE_MEMBERS:
                raise TraceError(
                    "tracestate must not contain more than %d members"
                    % MAX_TRACESTATE_MEMBERS
                )

    if updates is not None:
        if not isinstance(updates, (list, tuple)):
            raise TraceError("tracestate_updates must be a list")
        for upd in updates:
            if not isinstance(upd, dict) or "key" not in upd or "value" not in upd:
                raise TraceError("tracestate update requires 'key' and 'value'")
            key = _validate_tracestate_key(upd["key"], "tracestate update")
            value = upd["value"]
            if value is None:
                index = index_by_key.pop(key, None)
                if index is not None:
                    del entries[index]
                    for other_key, other_index in index_by_key.items():
                        if other_index > index:
                            index_by_key[other_key] = other_index - 1
            else:
                value = _validate_tracestate_value(value, "tracestate update")
                if key in index_by_key:
                    entries[index_by_key[key]][1] = value
                else:
                    if len(entries) >= MAX_TRACESTATE_MEMBERS:
                        raise TraceError(
                            "tracestate must not contain more than %d members"
                            % MAX_TRACESTATE_MEMBERS
                        )
                    index_by_key[key] = len(entries)
                    entries.append([key, value])

    serialized = ",".join("%s=%s" % (key, value) for key, value in entries)
    return serialized, entries


# --- Span tree / GenAI cost -------------------------------------------------


def _require_token(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TraceError("%s must be a non-negative integer, got %r" % (label, value))
    return value


def _require_rate(rates, name, model):
    if name not in rates:
        return 0
    value = rates[name]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TraceError(
            "pricing[%r][%r] must be a non-negative integer, got %r"
            % (model, name, value)
        )
    return value


def _optional_text(mapping, key, label):
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TraceError("%s must be a string, got %r" % (label, value))
    return value


def _validate_span_id(value, label):
    _check_hex(value, _SPAN_ID_RE, label)
    if value == _ZERO_SPAN_ID:
        raise TraceError("%s must not be all zero" % label)
    return value


def analyze_trace_case(payload, default_name="case"):
    """Analyze one trace case, returning the documented output contract.

    Raises :class:`TraceError` for an invalid traceparent/tracestate or an
    invalid span tree (orphans, cycles, duplicate/zero ids, multiple roots or
    spans from another trace).
    """
    if not isinstance(payload, dict):
        raise TraceError("Case payload must be an object")

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        name = default_name
    if not isinstance(name, str) or not name.strip():
        name = "case"
    name = name.strip()

    tc = parse_traceparent(payload.get("traceparent"))
    ts_str, ts_entries = normalize_tracestate(
        payload.get("tracestate"), payload.get("tracestate_updates")
    )
    tc["tracestate"] = ts_str
    tc["tracestate_entries"] = ts_entries

    pricing = payload.get("pricing") or {}
    if not isinstance(pricing, dict):
        raise TraceError("pricing must be an object")

    raw_spans = payload.get("spans")
    if not isinstance(raw_spans, list) or not raw_spans:
        raise TraceError("spans must be a non-empty list")

    trace_id = tc["trace_id"]
    nodes = {}
    root_id = None

    for position, span in enumerate(raw_spans):
        if not isinstance(span, dict):
            raise TraceError("span #%d must be an object" % position)

        span_id = _validate_span_id(span.get("span_id"), "span_id")
        if span_id in nodes:
            raise TraceError("duplicate span_id %r" % span_id)

        parent_id = span.get("parent_span_id")
        if parent_id is not None:
            parent_id = _validate_span_id(parent_id, "parent_span_id")
            if parent_id == span_id:
                raise TraceError("span %r must not be its own parent" % span_id)

        span_trace_id = span.get("trace_id")
        _check_hex(span_trace_id, _TRACE_ID_RE, "span trace_id")
        if span_trace_id == _ZERO_TRACE_ID:
            raise TraceError("span trace_id must not be all zero")
        if span_trace_id != trace_id:
            raise TraceError(
                "span %r belongs to trace %r, expected %r (cross-trace span)"
                % (span_id, span_trace_id, trace_id)
            )

        status = span.get("status", "OK")
        if status not in ("OK", "ERROR"):
            raise TraceError("span %r has unsupported status %r" % (span_id, status))

        attrs = span.get("attributes")
        if attrs is None:
            attrs = {}
        if not isinstance(attrs, dict):
            raise TraceError("span %r attributes must be an object" % span_id)

        model = _optional_text(attrs, "gen_ai.request.model", "gen_ai.request.model")
        rates = {}
        if model is not None:
            rates = pricing.get(model) or {}
            if not isinstance(rates, dict):
                raise TraceError("pricing[%r] must be an object" % model)

        input_rate = _require_rate(rates, "input_per_m", model)
        cache_read_rate = _require_rate(rates, "cache_read_per_m", model)
        cache_write_rate = _require_rate(rates, "cache_write_per_m", model)
        output_rate = _require_rate(rates, "output_per_m", model)

        input_tokens = _require_token(
            attrs.get("gen_ai.usage.input_tokens", 0), "gen_ai.usage.input_tokens"
        )
        output_tokens = _require_token(
            attrs.get("gen_ai.usage.output_tokens", 0), "gen_ai.usage.output_tokens"
        )
        cache_read = _require_token(
            attrs.get("gen_ai.usage.cache_read_input_tokens", 0),
            "gen_ai.usage.cache_read_input_tokens",
        )
        cache_creation = _require_token(
            attrs.get("gen_ai.usage.cache_creation_input_tokens", 0),
            "gen_ai.usage.cache_creation_input_tokens",
        )

        # input_tokens is the total including cached tokens; cached portions
        # must not be billed again at the full input rate.
        if cache_read + cache_creation > input_tokens:
            raise TraceError(
                "span %r cache tokens (%d read + %d creation) exceed "
                "input tokens (%d)" % (span_id, cache_read, cache_creation, input_tokens)
            )
        uncached = input_tokens - cache_read - cache_creation

        agent = _optional_text(attrs, "gen_ai.agent.name", "gen_ai.agent.name")
        if not agent:
            agent = _optional_text(span, "name", "span name") or ""

        # Exact integer arithmetic: price is micro-USD per 1M tokens, so
        # tokens * price is pico-USD.  ERROR spans are billed too so that
        # failed retries still contribute to the failure attribution.
        self_pico = (
            uncached * input_rate
            + cache_read * cache_read_rate
            + cache_creation * cache_write_rate
            + output_tokens * output_rate
        )

        nodes[span_id] = {
            "span_id": span_id,
            "parent_span_id": parent_id,
            "agent": agent,
            "model": model,
            "status": status,
            "uncached": uncached,
            "cache_read": cache_read,
            "cache_creation": cache_creation,
            "output": output_tokens,
            "self_pico": self_pico,
            "children": [],
        }

    # --- tree structure validation -------------------------------------
    for node in nodes.values():
        parent_id = node["parent_span_id"]
        if parent_id is None:
            if root_id is not None:
                raise TraceError(
                    "trace must have exactly one root span; found %r and %r"
                    % (root_id, node["span_id"])
                )
            root_id = node["span_id"]
        elif parent_id not in nodes:
            raise TraceError(
                "span %r references missing parent %r (orphan)"
                % (node["span_id"], parent_id)
            )
        else:
            nodes[parent_id]["children"].append(node["span_id"])

    if root_id is None:
        raise TraceError("trace has no root span (parent_span_id null is required)")

    for node in nodes.values():
        node["children"].sort()

    # Iterative cycle detection: each node has at most one parent, so walking
    # the parent chain either reaches a root or revisits a node on that path.
    state = {}  # absent = unvisited, 1 = on current path, 2 = resolved
    for start in nodes:
        if state.get(start) == 2:
            continue
        path = []
        current = start
        while current is not None and state.get(current, 0) == 0:
            state[current] = 1
            path.append(current)
            current = nodes[current]["parent_span_id"]
        if current is not None and state.get(current) == 1:
            raise TraceError("span tree contains a cycle at %r" % current)
        for seen_id in path:
            state[seen_id] = 2

    # --- depth + subtree pico (bottom-up) -----------------------------
    depth = {}
    order = []
    stack = [root_id]
    depth[root_id] = 0
    while stack:
        span_id = stack.pop()
        order.append(span_id)
        for child in reversed(nodes[span_id]["children"]):
            depth[child] = depth[span_id] + 1
            stack.append(child)

    if len(order) != len(nodes):
        raise TraceError("span tree is disconnected from its root span")

    subtree_pico = {}
    for span_id in reversed(order):
        total = nodes[span_id]["self_pico"]
        for child in nodes[span_id]["children"]:
            total += subtree_pico[child]
        subtree_pico[span_id] = total

    # --- aggregate agents + totals ------------------------------------
    spans_out = []
    ag_map = {}
    total_pico = 0
    failed_pico = 0
    failed_spans = 0

    for span_id in sorted(nodes):
        node = nodes[span_id]
        self_pico = node["self_pico"]
        is_failed = node["status"] == "ERROR"

        total_pico += self_pico
        if is_failed:
            failed_pico += self_pico
            failed_spans += 1

        agent = node["agent"]
        agg = ag_map.setdefault(
            agent,
            {"spans": 0, "failed": 0, "self_pico": 0, "failed_pico": 0, "sub_pico": 0},
        )
        agg["spans"] += 1
        agg["self_pico"] += self_pico
        if is_failed:
            agg["failed"] += 1
            agg["failed_pico"] += self_pico

        parent_id = node["parent_span_id"]
        if parent_id is None or nodes[parent_id]["agent"] != agent:
            agg["sub_pico"] += subtree_pico[span_id]

        spans_out.append(
            {
                "span_id": span_id,
                "parent_span_id": parent_id,
                "agent": agent,
                "model": node["model"],
                "status": node["status"],
                "depth": depth[span_id],
                "children": node["children"],
                "uncached_input_tokens": node["uncached"],
                "cache_read_tokens": node["cache_read"],
                "cache_creation_tokens": node["cache_creation"],
                "output_tokens": node["output"],
                "self_cost_micro_usd": _micro(self_pico),
                "subtree_cost_micro_usd": _micro(subtree_pico[span_id]),
            }
        )

    agents_out = [
        {
            "agent": agent,
            "span_count": agg["spans"],
            "failed_span_count": agg["failed"],
            "self_cost_micro_usd": _micro(agg["self_pico"]),
            "failed_cost_micro_usd": _micro(agg["failed_pico"]),
            "subtree_cost_micro_usd": _micro(agg["sub_pico"]),
        }
        for agent, agg in sorted(ag_map.items())
    ]

    if total_pico > 0:
        failed_cost_bps = (failed_pico * 10000 + total_pico // 2) // total_pico
    else:
        failed_cost_bps = 0

    return {
        "name": name,
        "valid": True,
        "error": None,
        "trace_context": tc,
        "root_span_id": root_id,
        "spans": spans_out,
        "agents": agents_out,
        "totals": {
            "span_count": len(nodes),
            "failed_span_count": failed_spans,
            "total_cost_micro_usd": _micro(total_pico),
            "failed_cost_micro_usd": _micro(failed_pico),
            "failed_cost_bps": failed_cost_bps,
        },
    }
