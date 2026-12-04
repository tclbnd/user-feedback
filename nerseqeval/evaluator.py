"""NER sequence chunking, scheme validation and entity-level evaluation.

Implements the CoNLL-2003 / Nakayama ``seqeval`` conventions for the
``IOB1``, ``IOB2`` and ``IOBES`` tagging schemes:

* tags are parsed into ``(prefix, entity_type)`` and validated against the
  prefix set of the requested scheme (``O`` / ``B-I`` / ``B-I-E-S``);
* sequences are decoded into *entity spans* ``(entity_type, start, end)``
  with ``end`` exclusive, in both a lenient (``strict=False``) and a strict
  (``strict=True``) mode.  Lenient decoding applies the CoNLL boundary
  heuristics so malformed input still yields spans; strict decoding
  additionally records :data:`ILLEGAL_TRANSITION` /
  :data:`UNCLOSED_ENTITY` diagnostics according to the well-formedness
  rules of each scheme;
* evaluation matches whole entity spans (same type + exact ``start`` /
  ``end``) and reports per-type counts together with ``micro``, ``macro``
  and support-``weighted`` precision / recall / F1 (``0/0`` -> ``0.0``);
* soft diagnostics are collected across every ``gold`` and ``pred``
  sequence and emitted de-duplicated and sorted.

Hard, non-recoverable input problems (sequence length mismatch or an
illegal tag for the selected scheme) abort the evaluation with the
corresponding ``error_code`` instead of producing metrics.
"""
from collections import defaultdict

# Supported schemes and the tag prefixes each one allows.
_PREFIXES = {
    "IOB1": frozenset(("B", "I")),
    "IOB2": frozenset(("B", "I")),
    "IOBES": frozenset(("B", "I", "E", "S")),
}

# Hard error codes: the evaluation cannot proceed when one of these fires.
LENGTH_MISMATCH = "LENGTH_MISMATCH"
INVALID_TAG = "INVALID_TAG"

# Soft diagnostic codes: evaluation still completes and these are reported.
ILLEGAL_TRANSITION = "ILLEGAL_TRANSITION"
UNCLOSED_ENTITY = "UNCLOSED_ENTITY"
EMPTY_GOLD_ENTITIES = "EMPTY_GOLD_ENTITIES"
BOUNDARY_ONLY_MISMATCH = "BOUNDARY_ONLY_MISMATCH"

_ALL_DIAGNOSTICS = (
    ILLEGAL_TRANSITION, UNCLOSED_ENTITY, EMPTY_GOLD_ENTITIES, BOUNDARY_ONLY_MISMATCH,
)


def _r6(v):
    """Round to 6 decimals, normalising negative zero to ``0.0``."""
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if (tp + fp) else 0.0
    r = tp / (tp + fn) if (tp + fn) else 0.0
    f = (2 * p * r / (p + r)) if (p + r) else 0.0
    return p, r, f


def _parse_tag(tag):
    """Split ``"<prefix>-<type>"`` into ``(prefix, type)``; ``O`` -> ``(O, None)``.

    Returns ``None`` for syntactically malformed tags (missing prefix,
    missing separator or empty type).
    """
    if not isinstance(tag, str) or not tag:
        return None
    if tag == "O":
        return "O", None
    if "-" not in tag:
        return None
    prefix, _, entity_type = tag.partition("-")
    if not prefix or not entity_type:
        return None
    return prefix, entity_type


def _validate(scheme, sequences):
    """Return a hard error code for the first invalid sequence, else ``None``.

    Per sequence, a length difference is reported before an illegal tag,
    matching the order in which the README lists the two hard error codes.
    """
    allowed = _PREFIXES[scheme]
    for seq in sequences:
        gold, pred = seq["gold"], seq["pred"]
        if len(gold) != len(pred):
            return LENGTH_MISMATCH
        for tag in list(gold) + list(pred):
            parsed = _parse_tag(tag)
            if parsed is None:
                return INVALID_TAG
            prefix = parsed[0]
            if prefix != "O" and prefix not in allowed:
                return INVALID_TAG
    return None


def _chunk_iob(scheme, tags, strict):
    """Decode IOB1 / IOB2 tag sequences into ``(type, start, end)`` spans.

    Lenient mode follows the CoNLL-2003 ``conlleval`` boundary heuristic:
    a new entity starts on every ``B``, and on any ``I`` whose context
    cannot continue the previous entity (sequence start, preceding ``O``,
    or an ``I`` of a different type).  Under IOB1 a same-type ``I`` after
    an ``I`` stays inside one entity -- only a ``B`` splits two adjacent
    same-type entities.

    Strict mode additionally enforces the well-formedness rules of each
    scheme while still emitting the same CoNLL spans.
    """
    spans = []
    diagnostics = set()
    cur_type = None
    cur_start = -1
    prev_prefix = None
    prev_type = None
    for i, tag in enumerate(tags):
        prefix, entity_type = _parse_tag(tag)
        if prefix == "O":
            if cur_type is not None:
                spans.append((cur_type, cur_start, i))
                cur_type = None
            prev_prefix, prev_type = "O", None
            continue

        start_new = False
        if cur_type is None:
            start_new = True
        elif prefix == "B":
            # In IOB2 every B opens an entity; in IOB1 a B is legal only
            # when splitting two adjacent same-type entities, but either
            # way it marks the start of a new span.
            start_new = True
        elif entity_type != cur_type:
            # An I- of another type cannot extend the current entity.
            start_new = True
        # Otherwise (IOB1/IOB2 same-type I while an entity of that type is
        # open) the token continues the current entity.  In IOB1 an I after
        # a same-type I is therefore one entity; only B splits adjacent
        # same-type entities -- handled by the B branch above.

        if start_new:
            if cur_type is not None:
                spans.append((cur_type, cur_start, i))
            cur_type, cur_start = entity_type, i

        if strict:
            if scheme == "IOB2":
                # Every entity must begin with B: a lone/leading I is illegal.
                if prefix == "I" and (i == 0 or prev_prefix == "O" or prev_type != entity_type):
                    diagnostics.add(ILLEGAL_TRANSITION)
            else:  # IOB1
                # B is only legal when it splits two adjacent same-type
                # entities, i.e. right after a B or I of the same type.
                if prefix == "B" and not (
                    prev_prefix in ("B", "I") and prev_type == entity_type
                ):
                    diagnostics.add(ILLEGAL_TRANSITION)

        prev_prefix, prev_type = prefix, entity_type

    if cur_type is not None:
        spans.append((cur_type, cur_start, len(tags)))
    return spans, diagnostics


def _chunk_iobes(tags, strict):
    """Decode IOBES tag sequences into ``(type, start, end)`` spans.

    Lenient mode follows the Nakayama ``seqeval`` IOBES heuristic:
    ``S``/``E`` are singleton boundaries, ``B`` opens an entity, a bare
    ``I`` (or an ``I`` that follows a different type) opens a new one and
    an ``E`` without an opener is treated as a singleton.

    Strict mode enforces full IOBES well-formedness:
    ``B``/``I`` may only occur inside an entity of the matching type,
    ``E`` must close one and ``S``/``O`` require no open entity; any
    violation records :data:`ILLEGAL_TRANSITION`, and an entity still open
    at sequence end records :data:`UNCLOSED_ENTITY`.
    """
    spans = []
    diagnostics = set()
    cur_type = None
    cur_start = -1
    prev_prefix = None
    prev_type = None
    for i, tag in enumerate(tags):
        prefix, entity_type = _parse_tag(tag)

        if prefix == "O":
            if strict and cur_type is not None:
                # Open entity interrupted by O: bad transition and unclosed.
                diagnostics.add(ILLEGAL_TRANSITION)
                diagnostics.add(UNCLOSED_ENTITY)
            if cur_type is not None:
                spans.append((cur_type, cur_start, i))
                cur_type = None
            prev_prefix, prev_type = "O", None
            continue

        if prefix == "S":
            if strict and cur_type is not None:
                diagnostics.add(ILLEGAL_TRANSITION)
                diagnostics.add(UNCLOSED_ENTITY)
            if cur_type is not None:
                spans.append((cur_type, cur_start, i))
            spans.append((entity_type, i, i + 1))
            cur_type = None
            prev_prefix, prev_type = "S", entity_type
            continue

        if prefix == "E":
            if cur_type is None:
                # Lenient: E without an opener is a singleton.
                spans.append((entity_type, i, i + 1))
                if strict:
                    diagnostics.add(ILLEGAL_TRANSITION)
            else:
                if strict and entity_type != cur_type:
                    diagnostics.add(ILLEGAL_TRANSITION)
                spans.append((cur_type, cur_start, i + 1))
                cur_type = None
            prev_prefix, prev_type = "E", entity_type
            continue

        if prefix == "B":
            if strict and cur_type is not None:
                diagnostics.add(ILLEGAL_TRANSITION)
                diagnostics.add(UNCLOSED_ENTITY)
            if cur_type is not None:
                spans.append((cur_type, cur_start, i))
            cur_type, cur_start = entity_type, i
            prev_prefix, prev_type = "B", entity_type
            continue

        # prefix == "I"
        if cur_type is None:
            # Lenient: a bare I (or I after O) opens an entity.
            if strict:
                diagnostics.add(ILLEGAL_TRANSITION)
            cur_type, cur_start = entity_type, i
        elif entity_type != cur_type:
            if strict:
                diagnostics.add(ILLEGAL_TRANSITION)
                diagnostics.add(UNCLOSED_ENTITY)
            spans.append((cur_type, cur_start, i))
            cur_type, cur_start = entity_type, i
        prev_prefix, prev_type = "I", entity_type

    if cur_type is not None:
        # Entity never closed with E at sequence end.
        if strict:
            diagnostics.add(UNCLOSED_ENTITY)
        spans.append((cur_type, cur_start, len(tags)))
    return spans, diagnostics


def _chunk(scheme, tags, strict):
    if scheme == "IOBES":
        return _chunk_iobes(tags, strict)
    return _chunk_iob(scheme, tags, strict)


def _boundary_only(gold_spans, pred_spans):
    """True if same-type gold/pred entities overlap but never coincide exactly."""
    for g_type, g_start, g_end in gold_spans:
        g_overlap = [
            (p_start, p_end)
            for p_type, p_start, p_end in pred_spans
            if p_type == g_type and p_start < g_end and g_start < p_end
        ]
        if g_overlap and not any(g_start == ps and g_end == pe for ps, pe in g_overlap):
            return True
    return False


def _empty_result(scheme, strict, error_code):
    zero = {"precision": 0.0, "recall": 0.0, "f1": 0.0}
    return {
        "op": "evaluate",
        "ok": False,
        "error_code": error_code,
        "scheme": scheme,
        "strict": strict,
        "micro": dict(zero),
        "macro": dict(zero),
        "weighted": dict(zero),
        "per_type": {},
        "diagnostics": [],
    }


def evaluate_ner(scheme, sequences, strict=False):
    """Evaluate one ``evaluate`` operation and return the result dict."""
    if scheme not in _PREFIXES:
        raise ValueError(f"unsupported scheme: {scheme!r}")
    strict = bool(strict)

    hard_error = _validate(scheme, sequences)
    if hard_error is not None:
        return _empty_result(scheme, strict, hard_error)

    # type -> [tp, fp, fn]
    counts = defaultdict(lambda: [0, 0, 0])
    diagnostics = set()

    for seq in sequences:
        gold_spans, gold_diag = _chunk(scheme, seq["gold"], strict)
        pred_spans, pred_diag = _chunk(scheme, seq["pred"], strict)
        diagnostics.update(gold_diag)
        diagnostics.update(pred_diag)

        if not gold_spans:
            diagnostics.add(EMPTY_GOLD_ENTITIES)
        if _boundary_only(gold_spans, pred_spans):
            diagnostics.add(BOUNDARY_ONLY_MISMATCH)

        # Exact entity-span matching: (type, start, end) set intersection.
        gold_set = set(gold_spans)
        pred_set = set(pred_spans)
        for entity_type, _, _ in gold_spans:
            counts[entity_type]  # ensure type appears even with zero predictions
        for entity_type, start, end in pred_spans:
            if (entity_type, start, end) in gold_set:
                counts[entity_type][0] += 1  # tp
            else:
                counts[entity_type][1] += 1  # fp
        for entity_type, start, end in gold_spans:
            if (entity_type, start, end) not in pred_set:
                counts[entity_type][2] += 1  # fn

    per_type = {}
    total_tp = total_fp = total_fn = 0
    macro_p = macro_r = macro_f = 0.0
    weighted_p = weighted_r = weighted_f = 0.0
    total_support = 0

    for entity_type in sorted(counts):
        tp, fp, fn = counts[entity_type]
        support = tp + fn
        total_tp += tp
        total_fp += fp
        total_fn += fn
        p, r, f = _prf(tp, fp, fn)
        per_type[entity_type] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "support": support,
            "precision": _r6(p),
            "recall": _r6(r),
            "f1": _r6(f),
        }
        macro_p += p
        macro_r += r
        macro_f += f
        weighted_p += p * support
        weighted_r += r * support
        weighted_f += f * support
        total_support += support

    n_types = len(per_type)
    micro_p, micro_r, micro_f = _prf(total_tp, total_fp, total_fn)
    if n_types:
        macro = {
            "precision": _r6(macro_p / n_types),
            "recall": _r6(macro_r / n_types),
            "f1": _r6(macro_f / n_types),
        }
    else:
        macro = {"precision": 0.0, "recall": 0.0, "f1": 0.0}
    if total_support:
        weighted = {
            "precision": _r6(weighted_p / total_support),
            "recall": _r6(weighted_r / total_support),
            "f1": _r6(weighted_f / total_support),
        }
    else:
        weighted = {"precision": 0.0, "recall": 0.0, "f1": 0.0}

    return {
        "op": "evaluate",
        "ok": True,
        "error_code": None,
        "scheme": scheme,
        "strict": strict,
        "micro": {
            "precision": _r6(micro_p),
            "recall": _r6(micro_r),
            "f1": _r6(micro_f),
        },
        "macro": macro,
        "weighted": weighted,
        "per_type": per_type,
        "diagnostics": sorted(d for d in diagnostics if d in _ALL_DIAGNOSTICS),
    }


def run_scenario(operations):
    return [
        evaluate_ner(item["scheme"], item["sequences"], strict=item.get("strict", False))
        for item in operations
    ]
