"""OpenMetrics 1.0 family level parser and semantic validator."""

import math

from .parser import (
    FAMILY_TYPES,
    METRIC_NAME_HEAD,
    TYPE_SUFFIXES,
    UNIT_TEXT_RE,
    MetricParseError,
    MetricSchemaError,
    is_valid_metric_name,
    parse_help_text,
    parse_label_set,
    parse_timestamp,
    parse_value,
    strip_type_suffixes,
)

__all__ = ["MetricSchemaError", "MetricParseError", "parse_openmetrics", "evaluate_case"]


# Sample name suffixes that are legal per family type.  ``None`` means every
# otherwise-valid metric name is accepted (base-name families).
_ALLOWED_SUFFIXES = {
    "counter": ("_total", "_created"),
    "histogram": ("_bucket", "_sum", "_count", "_created"),
    "gaugehistogram": ("_bucket", "_gsum", "_gcount", "_created"),
    "summary": ("_sum", "_count", "_created", "_min", "_max"),
    "stateset": None,
    "info": ("_info",),
    "gauge": None,
    "unknown": None,
}

_BUCKET_TYPES = frozenset({"histogram", "gaugehistogram"})


def _values_equal(left, right):
    """Float equality that also treats two NaNs as equal."""
    if math.isnan(left) and math.isnan(right):
        return True
    return left == right


class _OpenMetricsParser:
    """Single-pass state machine for one exposition payload."""

    def __init__(self, text):
        self.text = text
        self.families = {}
        self.order = []
        # Last timestamp per time series (sample name + sorted label items).
        self.timelines = {}

    # ------------------------------------------------------------------
    # Family bookkeeping
    # ------------------------------------------------------------------
    def _ensure_family(self, name):
        fam = self.families.get(name)
        if fam is None:
            fam = {
                "name": name,
                "type": "unknown",
                "help": "",
                "unit": "",
                "samples": [],
                "_seen_sample": False,
                "_metadata": set(),
            }
            self.families[name] = fam
            self.order.append(name)
        return fam

    def _resolve_family(self, sample_name):
        """Map a sample name to the family it belongs to.

        Exact matches win; otherwise the longest type-specific suffix that
        resolves to a declared family is stripped.  Unknown samples create
        an ``unknown`` family named after the full sample name.
        """
        if sample_name in self.families:
            return self.families[sample_name]
        for suffix in TYPE_SUFFIXES:
            if sample_name.endswith(suffix):
                base = sample_name[: -len(suffix)]
                if base and base in self.families:
                    return self.families[base]
        fam = self._ensure_family(sample_name)
        return fam

    # ------------------------------------------------------------------
    # Metadata lines
    # ------------------------------------------------------------------
    def _metadata(self, directive, line):
        # line is the payload after "# "; ABNF requires single SP separators.
        pieces = line.split(" ")
        if len(pieces) < 3:
            raise MetricParseError(
                "SYNTAX_ERROR", f"malformed #{directive} metadata line"
            )
        family_name, rest = pieces[1], pieces[2:]
        if not is_valid_metric_name(family_name):
            raise MetricParseError(
                "SYNTAX_ERROR", f"invalid metric name: {family_name!r}"
            )
        fam = self._ensure_family(family_name)
        if fam["_seen_sample"]:
            raise MetricParseError(
                "METADATA_AFTER_SAMPLE",
                f"#{directive} metadata for {family_name!r} appears after samples",
            )
        if directive in fam["_metadata"]:
            raise MetricParseError(
                "DUPLICATE_METADATA",
                f"duplicate #{directive} metadata for {family_name!r}",
            )
        fam["_metadata"].add(directive)

        if directive == "TYPE":
            if len(rest) != 1:
                raise MetricParseError(
                    "SYNTAX_ERROR", "TYPE metadata requires exactly one type"
                )
            ftype = rest[0]
            if ftype not in FAMILY_TYPES:
                raise MetricParseError(
                    "SYNTAX_ERROR", f"unknown metric type: {ftype!r}"
                )
            fam["type"] = ftype
        elif directive == "UNIT":
            if len(rest) != 1:
                raise MetricParseError(
                    "SYNTAX_ERROR", "UNIT metadata requires exactly one unit"
                )
            unit = rest[0]
            if not unit or UNIT_TEXT_RE.match(unit) is None:
                raise MetricParseError(
                    "SYNTAX_ERROR", f"invalid unit text: {unit!r}"
                )
            fam["unit"] = unit
            if not family_name.endswith("_" + unit):
                raise MetricParseError(
                    "UNIT_SUFFIX_MISMATCH",
                    f"family {family_name!r} does not end with unit suffix _{unit!r}",
                )
        else:  # HELP
            payload = " ".join(rest)
            fam["help"] = parse_help_text(payload)

    # ------------------------------------------------------------------
    # Sample lines
    # ------------------------------------------------------------------
    def _parse_sample_line(self, line):
        # metric-name [ label-set ] SP value [ SP timestamp ]
        head = METRIC_NAME_HEAD.match(line)
        if head is None:
            raise MetricParseError("SYNTAX_ERROR", "invalid metric name")
        name = head.group(0)
        pos = head.end()
        labels = {}
        if pos < len(line) and line[pos] == "{":
            labels, pos = parse_label_set(line, pos)
        if pos >= len(line) or line[pos] != " ":
            raise MetricParseError(
                "SYNTAX_ERROR", "expected space before sample value"
            )
        pos += 1
        tokens = line[pos:].split(" ")
        if len(tokens) not in (1, 2) or not tokens[0] or (
            len(tokens) == 2 and not tokens[1]
        ):
            raise MetricParseError("SYNTAX_ERROR", "malformed sample line")
        value = parse_value(tokens[0])
        timestamp = parse_timestamp(tokens[1]) if len(tokens) == 2 else None
        return name, labels, value, timestamp

    def _check_suffix(self, fam, sample_name, labels):
        ftype = fam["type"]
        allowed = _ALLOWED_SUFFIXES[ftype]
        if allowed is None:
            return
        base = fam["name"]
        # Tolerate Prometheus counter families declared with the _total
        # suffix in their TYPE line: an exact-name sample is legal only in
        # that case; OpenMetrics counters otherwise must use _total.
        if ftype == "counter":
            if sample_name in (base + "_total", base + "_created"):
                return
            if base.endswith("_total") and sample_name == base:
                return
            raise MetricParseError(
                "INVALID_SUFFIX",
                f"counter sample {sample_name!r} must use the '_total' suffix",
            )
        if sample_name == base:
            # Summary quantile points use the family base name together
            # with a 'quantile' label; everything else needs a suffix.
            if ftype == "summary" and "quantile" in labels:
                return
            raise MetricParseError(
                "INVALID_SUFFIX",
                f"{ftype} sample {sample_name!r} must use a type-specific suffix",
            )
        for suffix in allowed:
            if sample_name == base + suffix:
                return
        raise MetricParseError(
            "INVALID_SUFFIX",
            f"sample {sample_name!r} is not a legal {ftype} series of family {base!r}",
        )

    def _check_unit(self, fam, sample_name):
        unit = fam["unit"]
        if not unit:
            return
        base = strip_type_suffixes(sample_name)
        if not base.endswith("_" + unit):
            raise MetricParseError(
                "UNIT_SUFFIX_MISMATCH",
                f"sample {sample_name!r} does not carry unit suffix _{unit!r}",
            )

    def _sample(self, line):
        name, labels, value, timestamp = self._parse_sample_line(line)
        fam = self._resolve_family(name)
        ftype = fam["type"]
        fam["_seen_sample"] = True

        self._check_suffix(fam, name, labels)
        self._check_unit(fam, name)

        # Inline per-series semantics.
        if ftype == "counter" and name.endswith("_total") and value < 0:
            raise MetricParseError(
                "NEGATIVE_COUNTER", f"counter sample {name!r} has negative value"
            )
        if ftype == "stateset":
            state_label = fam["name"]
            if state_label not in labels:
                raise MetricParseError(
                    "INVALID_STATESET",
                    f"stateset sample {name!r} is missing the {state_label!r} label",
                )
            if value not in (0.0, 1.0):
                raise MetricParseError(
                    "INVALID_STATESET",
                    f"stateset sample {name!r} value must be 0 or 1, got {value}",
                )
        if ftype == "info":
            if value != 1.0:
                raise MetricParseError(
                    "INVALID_INFO",
                    f"info sample {name!r} value must be 1, got {value}",
                )
        if ftype in _BUCKET_TYPES and name.endswith("_bucket"):
            if "le" not in labels:
                raise MetricParseError(
                    "SYNTAX_ERROR",
                    f"bucket sample {name!r} is missing the 'le' label",
                )
        if ftype in _BUCKET_TYPES and not name.endswith("_bucket") and "le" in labels:
            raise MetricParseError(
                "SYNTAX_ERROR",
                f"non-bucket sample {name!r} must not carry the 'le' label",
            )

        if timestamp is not None:
            key = (name, tuple(sorted(labels.items())))
            previous = self.timelines.get(key)
            if previous is not None and timestamp <= previous:
                raise MetricParseError(
                    "OUT_OF_ORDER_TIMESTAMP",
                    f"timeline {name!r} timestamp {timestamp:g} is not greater "
                    f"than previous {previous:g}",
                )
            self.timelines[key] = timestamp

        fam["samples"].append(
            {
                "name": name,
                "labels": labels,
                "value": value,
                "timestamp": timestamp,
            }
        )

    # ------------------------------------------------------------------
    # Histogram / gaugehistogram final pass
    # ------------------------------------------------------------------
    def _check_bucket_families(self):
        for family_name in self.order:
            fam = self.families[family_name]
            if fam["type"] not in _BUCKET_TYPES:
                continue
            # A metadata-only family (TYPE/UNIT/HELP without any samples)
            # has no series whose internal consistency could be checked.
            if not fam["samples"]:
                continue
            # Groups keyed by every label except "le".
            groups = {}
            for sample in fam["samples"]:
                if not sample["name"].endswith("_bucket"):
                    continue
                key = tuple(
                    (k, v) for k, v in sample["labels"].items() if k != "le"
                )
                groups.setdefault(key, []).append(sample)

            if not groups:
                raise MetricParseError(
                    "MISSING_INF_BUCKET",
                    f"{fam['type']} family {family_name!r} has no bucket samples",
                )

            for key, buckets in groups.items():
                parsed = []
                seen_values = {}
                for bucket in buckets:
                    raw_le = bucket["labels"]["le"]
                    try:
                        le_value = parse_value(raw_le)
                    except MetricParseError:
                        raise MetricParseError(
                            "SYNTAX_ERROR",
                            f"invalid 'le' label value: {raw_le!r}",
                        )
                    signature = (
                        math.isnan(le_value),
                        None if math.isnan(le_value) else le_value,
                        raw_le,
                    )
                    if signature in seen_values:
                        raise MetricParseError(
                            "DUPLICATE_BUCKET",
                            f"duplicate le={raw_le!r} bucket in {family_name!r}",
                        )
                    seen_values[signature] = True
                    parsed.append((le_value, raw_le, bucket["value"]))

                inf_entries = [
                    item for item in parsed if item[1] == "+Inf"
                ]
                if not inf_entries:
                    raise MetricParseError(
                        "MISSING_INF_BUCKET",
                        f"{fam['type']} family {family_name!r} is missing the +Inf bucket",
                    )

                if fam["type"] == "histogram":
                    ordered = sorted(parsed, key=lambda item: item[0])
                    previous = None
                    for le_value, raw_le, bound_count in ordered:
                        if previous is not None and bound_count < previous:
                            raise MetricParseError(
                                "NON_MONOTONIC_BUCKET",
                                f"bucket count decreases at le={raw_le!r} in {family_name!r}",
                            )
                        previous = bound_count
                    inf_value = inf_entries[0][2]
                else:
                    inf_value = inf_entries[0][2]

                count_label = "gcount" if fam["type"] == "gaugehistogram" else "count"
                count_samples = [
                    sample
                    for sample in fam["samples"]
                    if sample["name"] == family_name + "_" + count_label
                    and tuple(
                        (k, v) for k, v in sample["labels"].items() if k != "le"
                    )
                    == key
                ]
                if not count_samples:
                    raise MetricParseError(
                        "HISTOGRAM_COUNT_MISMATCH",
                        f"{fam['type']} family {family_name!r} is missing the "
                        f"{count_label} sample aligned with its +Inf bucket",
                    )
                for count_sample in count_samples:
                    if not _values_equal(count_sample["value"], inf_value):
                        raise MetricParseError(
                            "HISTOGRAM_COUNT_MISMATCH",
                            f"{family_name!r} {count_label} {count_sample['value']!r} "
                            f"does not match +Inf bucket {inf_value!r}",
                        )

    # ------------------------------------------------------------------
    # Driver
    # ------------------------------------------------------------------
    def parse(self):
        if not isinstance(self.text, str):
            raise MetricSchemaError("text must be a string")

        if self.text == "":
            raise MetricParseError(
                "MISSING_EOF", "exposition must terminate with a '# EOF' line"
            )

        # OpenMetrics 1.0 mandates LF line endings and a trailing newline.
        if "\r" in self.text or not self.text.endswith("\n"):
            raise MetricParseError(
                "INVALID_LINE_ENDING",
                "exposition must use LF line endings and end with a newline",
            )

        lines = self.text.split("\n")
        # Final element after the trailing newline; it must be the only
        # empty remainder, so a blank line renders as an explicit "".
        lines.pop()

        eof_index = None
        for index, line in enumerate(lines):
            if line == "# EOF":
                eof_index = index
                break
        if eof_index is None:
            raise MetricParseError(
                "MISSING_EOF", "exposition must terminate with a '# EOF' line"
            )
        if eof_index != len(lines) - 1:
            raise MetricParseError(
                "TRAILING_AFTER_EOF", "content is not allowed after '# EOF'"
            )

        for index, line in enumerate(lines):
            if index == eof_index:
                break
            if line == "":
                continue
            if line.startswith("#"):
                if not line.startswith("# "):
                    raise MetricParseError(
                        "SYNTAX_ERROR", f"malformed comment/metadata line: {line!r}"
                    )
                directive = line[2:].split(" ", 1)[0]
                if directive in ("TYPE", "HELP", "UNIT"):
                    self._metadata(directive, line[2:])
                else:
                    raise MetricParseError(
                        "SYNTAX_ERROR", f"unknown metadata directive: #{directive}"
                    )
            else:
                self._sample(line)

        self._check_bucket_families()
        return [self._build_family(self.families[name]) for name in self.order]

    @staticmethod
    def _build_family(fam):
        samples = []
        for sample in fam["samples"]:
            value = sample["value"]
            if math.isnan(value):
                out_value = "NaN"
            elif math.isinf(value):
                out_value = "+Inf" if value > 0 else "-Inf"
            else:
                out_value = value
            samples.append(
                {
                    "name": sample["name"],
                    "labels": dict(sample["labels"]),
                    "value": out_value,
                    "timestamp": sample["timestamp"],
                }
            )
        return {
            "name": fam["name"],
            "type": fam["type"],
            "help": fam["help"],
            "unit": fam["unit"],
            "samples": samples,
        }


def parse_openmetrics(text):
    """Parse and validate one OpenMetrics 1.0 exposition payload.

    Returns the result contract described in the README; parse/semantic
    failures are reported via ``ok``/``error_code`` rather than raised.
    """
    try:
        families = _OpenMetricsParser(text).parse()
        return {
            "ok": True,
            "error_code": None,
            "error": None,
            "families": families,
        }
    except MetricParseError as exc:
        return {
            "ok": False,
            "error_code": exc.code,
            "error": exc.message,
            "families": [],
        }


def evaluate_case(case, default_name="case"):
    """Validate the case JSON schema and run every operation in order."""
    name = (
        case.get("name")
        if isinstance(case, dict)
        and isinstance(case.get("name"), str)
        and case.get("name")
        else default_name
    )
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise MetricSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise MetricSchemaError("operation must be an object")
            if op.get("op") != "parse":
                raise MetricSchemaError(f"unsupported op: {op.get('op')!r}")
            if not isinstance(op.get("text"), str):
                raise MetricSchemaError("parse operation requires a string 'text'")
            res = parse_openmetrics(op["text"])
            results.append({"op": "parse", **res})
        return {"name": name, "valid": True, "error": None, "results": results}
    except MetricSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
