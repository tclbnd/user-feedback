"""Mergeable DDSketch summaries for gateway/instance latency samples.

The implementation follows Masson et al., "DDSketch: A Fast and
Fully-Mergeable Quantile Sketch with Relative-Error Guarantees"
(PVLDB 2019): values are mapped to bounded logarithmic buckets with
gamma = 1 + alpha.  Positive and negative magnitudes live in separate
stores (indices are magnitude indices, so ascending index order is
descending value order on the negative side), and every sample with
``abs(value) <= zero_threshold`` (inclusive) is counted in the zero
bucket.

The public entry point stays ``replay(fixture)``; ``ddsketch_check.py``
drives the CLI and keeps the one-line JSON report convention.
"""

import argparse
import json
import math
from pathlib import Path


class InputError(ValueError):
    """A fixture/business error carrying one of the documented codes."""


DEFAULT_ALPHA = 0.01
DEFAULT_ZERO_THRESHOLD = 0.0
DEFAULT_MAX_BINS = 128
DEFAULT_COLLAPSE = "collapse_lowest"

COLLAPSE_LOWEST = "collapse_lowest"
COLLAPSE_HIGHEST = "collapse_highest"
COLLAPSE_STRATEGIES = (COLLAPSE_LOWEST, COLLAPSE_HIGHEST)


def number(value, code):
    """Validate a finite JSON number and return it as binary64 float."""
    if type(value) not in (int, float):
        raise InputError(code)
    try:
        result = float(value)
    except OverflowError as error:
        raise InputError(code) from error
    if not math.isfinite(result):
        raise InputError(code)
    return result


def positive_integer(value, code):
    """Require a genuine JSON integer (booleans are not integers here)."""
    if type(value) is not int:
        raise InputError(code)
    return value


def items(fixture, key):
    """Return a list-typed fixture field, or raise BAD_FIXTURE."""
    values = fixture.get(key, [])
    if not isinstance(values, list):
        raise InputError("BAD_FIXTURE")
    return values


def require_object(fixture):
    if not isinstance(fixture, dict):
        raise InputError("BAD_FIXTURE")
    return fixture


def parse_config(fixture):
    """Parse and validate the target sketch configuration."""
    alpha = number(fixture.get("alpha", DEFAULT_ALPHA), "INVALID_ALPHA")
    if not 0.0 < alpha < 1.0:
        raise InputError("INVALID_ALPHA")

    zero_threshold = number(
        fixture.get("zero_threshold", DEFAULT_ZERO_THRESHOLD),
        "INVALID_THRESHOLD",
    )
    if zero_threshold < 0.0:
        raise InputError("INVALID_THRESHOLD")

    max_bins = positive_integer(
        fixture.get("max_bins", DEFAULT_MAX_BINS), "INVALID_MAX_BINS"
    )
    if max_bins < 1:
        raise InputError("INVALID_MAX_BINS")

    collapse = fixture.get("collapse", DEFAULT_COLLAPSE)
    if not isinstance(collapse, str) or collapse not in COLLAPSE_STRATEGIES:
        raise InputError("INVALID_COLLAPSE")

    return alpha, zero_threshold, max_bins, collapse


def parse_values(fixture):
    return [number(value, "INVALID_VALUE") for value in items(fixture, "values")]


def parse_quantiles(fixture):
    parsed = []
    for request in items(fixture, "quantiles"):
        q = number(request, "INVALID_Q")
        if not 0.0 <= q <= 1.0:
            raise InputError("INVALID_Q")
        parsed.append(q)
    return parsed


def parse_merges(fixture, target_alpha, target_threshold):
    """Validate merge shards and return their raw samples in order.

    Every shard inherits the target configuration.  The logarithmic
    mapping is defined by alpha and the zero threshold, so both must
    match the target exactly; otherwise the summaries cannot share an
    index space and the merge is incompatible.  Capacity and collapse
    strategy always come from the target.
    """
    merged_samples = []
    for shard in items(fixture, "merges"):
        if not isinstance(shard, dict):
            raise InputError("BAD_FIXTURE")

        merged_samples.extend(parse_values(shard))

        if "alpha" in shard:
            shard_alpha = number(shard["alpha"], "INVALID_ALPHA")
            if not 0.0 < shard_alpha < 1.0:
                raise InputError("INVALID_ALPHA")
        else:
            shard_alpha = target_alpha

        if "zero_threshold" in shard:
            shard_threshold = number(
                shard["zero_threshold"], "INVALID_THRESHOLD"
            )
            if shard_threshold < 0.0:
                raise InputError("INVALID_THRESHOLD")
        else:
            shard_threshold = target_threshold

        if "max_bins" in shard:
            shard_max_bins = positive_integer(
                shard["max_bins"], "INVALID_MAX_BINS"
            )
            if shard_max_bins < 1:
                raise InputError("INVALID_MAX_BINS")

        if "collapse" in shard:
            shard_collapse = shard["collapse"]
            if (
                not isinstance(shard_collapse, str)
                or shard_collapse not in COLLAPSE_STRATEGIES
            ):
                raise InputError("INVALID_COLLAPSE")

        if shard_alpha != target_alpha or shard_threshold != target_threshold:
            raise InputError("INCOMPATIBLE_MERGE")

    return merged_samples


class SignedDDSketch:
    """Two logarithmic stores (positive / negative) plus a zero bucket."""

    def __init__(self, alpha, zero_threshold, max_bins, collapse):
        self.alpha = alpha
        self.zero_threshold = zero_threshold
        self.max_bins = max_bins
        self.collapse_strategy = collapse

        # gamma = 1 + alpha; keep log(gamma) as the canonical mapping
        # constant.  log1p rescues the sub-epsilon case where 1+alpha
        # would round to exactly 1 in binary64.
        self.log_gamma = math.log(1.0 + alpha)
        if self.log_gamma == 0.0:
            self.log_gamma = math.log1p(alpha)

        self.zero_count = 0
        self.pos_store = {}
        self.neg_store = {}

    def index_of(self, value):
        """Bucket index floor(log_gamma(|value|))."""
        return math.floor(math.log(abs(value)) / self.log_gamma)

    def value_of(self, index):
        """Representative value of a magnitude bucket: gamma**index."""
        try:
            return math.exp(index * self.log_gamma)
        except OverflowError:
            return math.inf

    def add(self, value):
        if abs(value) <= self.zero_threshold:
            # Inclusive boundary: |v| == zero_threshold is a zero sample.
            self.zero_count += 1
            return
        index = self.index_of(value)
        if value < 0.0:
            store = self.neg_store
        else:
            store = self.pos_store
        store[index] = store.get(index, 0) + 1

    def collapse(self, store):
        """Cap the number of non-empty bins using the target strategy.

        Bins are held as ``[index, count]`` sorted by ascending index.
        ``collapse_lowest`` absorbs the lowest bin into its neighbour
        toward the high end (the top ``max_bins`` indices survive with
        aggregated weights); ``collapse_highest`` is the mirror image
        and keeps the low end.  Total weight is preserved.
        """
        bins = [[index, count] for index, count in sorted(store.items())]
        while len(bins) > self.max_bins:
            if self.collapse_strategy == COLLAPSE_LOWEST:
                bins[1][1] += bins[0][1]
                del bins[0]
            else:
                bins[-2][1] += bins[-1][1]
                del bins[-1]
        return bins

    @staticmethod
    def store_report(bins):
        if not bins:
            return {"range": None, "bins": []}
        return {"range": [bins[0][0], bins[-1][0]], "bins": bins}

    def ordered_segments(self, pos_bins, neg_bins):
        """Return ``(weight, representative)`` in ascending value order.

        Negative magnitudes are traversed from the largest index (most
        negative) to the smallest; then the zero bucket; then positive
        indices ascending.
        """
        segments = []
        for index, count in reversed(neg_bins):
            segments.append((count, -self.value_of(index)))
        if self.zero_count:
            segments.append((self.zero_count, 0.0))
        for index, count in pos_bins:
            segments.append((count, self.value_of(index)))
        return segments

    def quantile_estimates(self, requests, count, pos_bins, neg_bins):
        if count == 0:
            return [None for _ in requests]

        segments = self.ordered_segments(pos_bins, neg_bins)
        estimates = []
        for q in requests:
            # Single rank convention for every legal quantile:
            # zero-based floor(q * (count - 1)), matching the raw replay.
            rank = math.floor(q * (count - 1))
            cumulative = 0
            estimate = None
            for weight, representative in segments:
                cumulative += weight
                if rank < cumulative:
                    estimate = representative
                    break
            if estimate is None:
                # Segment weights sum to count, so this is unreachable
                # unless arithmetic overflow corrupted the walk.
                raise InputError("NUMERIC_OVERFLOW")
            estimates.append(estimate)
        return estimates


def replay(fixture):
    """Build the merged DDSketch report for a parsed fixture object."""
    require_object(fixture)
    alpha, zero_threshold, max_bins, collapse = parse_config(fixture)
    samples = parse_values(fixture)
    quantile_requests = parse_quantiles(fixture)
    samples.extend(parse_merges(fixture, alpha, zero_threshold))

    count = len(samples)

    sketch = SignedDDSketch(alpha, zero_threshold, max_bins, collapse)
    try:
        for value in samples:
            sketch.add(value)
        pos_bins = sketch.collapse(sketch.pos_store)
        neg_bins = sketch.collapse(sketch.neg_store)
        quantiles = sketch.quantile_estimates(
            quantile_requests, count, pos_bins, neg_bins
        )
        total = sum(samples, 0.0)
    except OverflowError as error:
        raise InputError("NUMERIC_OVERFLOW") from error

    report = {
        "count": count,
        "min": min(samples) if samples else None,
        "max": max(samples) if samples else None,
        "sum": total,
        "zero_count": sketch.zero_count,
        "neg_store": sketch.store_report(neg_bins),
        "pos_store": sketch.store_report(pos_bins),
        "quantiles": quantiles,
    }

    # The report only carries finite binary64 floats; anything else is
    # reported as the documented overflow error instead of emitting
    # non-standard JSON Infinity/NaN.
    for key in ("min", "max", "sum"):
        value = report[key]
        if value is not None and not math.isfinite(value):
            raise InputError("NUMERIC_OVERFLOW")
    for value in quantiles:
        if value is not None and not math.isfinite(value):
            raise InputError("NUMERIC_OVERFLOW")

    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, help="path to the JSON fixture")
    parser.add_argument("--json", action="store_true", help="emit the JSON report")
    args = parser.parse_args(argv)

    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
        report = replay(fixture)
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {"error": {"code": "BAD_FIXTURE"}}
    except InputError as error:
        report = {"error": {"code": str(error)}}
    except (OverflowError, ValueError):
        report = {"error": {"code": "NUMERIC_OVERFLOW"}}

    print(json.dumps(report))
    return int("error" in report)


if __name__ == "__main__":
    raise SystemExit(main())
