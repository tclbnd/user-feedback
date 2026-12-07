"""Default extended grapheme cluster segmentation for an editing preview.

Implements the UAX #29 (Unicode 15.1.0) default grapheme cluster rules
GB1..GB999, including GB9c (Indic conjuncts) and GB11 (emoji ZWJ sequences).
Property tables come from ``fixtures/unicode15_1.json``; Hangul LV/LVT values
are derived per the Hangul Syllable Composition clauses because the property
file lists only L, V and T ranges.
"""

import argparse
import bisect
import json
import unicodedata
from pathlib import Path

PROPERTY_PATH = Path(__file__).with_name("fixtures") / "unicode15_1.json"

# Hangul syllable composition constants (Unicode Standard, chapter 3.12).
HANGUL_SBASE = 0xAC00
HANGUL_TCOUNT = 28
HANGUL_SCOUNT = 19 * 21 * HANGUL_TCOUNT


class PreviewError(ValueError):
    pass


class PropertyTable:
    """Range-backed lookup for Grapheme_Cluster_Break and related tables."""

    def __init__(self, data):
        self._starts = {}
        self._bounds = {}
        for table_name, table in (("gcb", data.get("gcb", {})),
                                  ("incb", data.get("incb", {}))):
            spans = []
            for name, ranges in table.items():
                for start, end in ranges:
                    spans.append((start, end, name))
            spans.sort()
            self._starts[table_name] = [span[0] for span in spans]
            self._bounds[table_name] = spans
        pictographic = [tuple(span) for span in data.get("extended_pictographic", [])]
        pictographic.sort()
        self._pictographic = pictographic

    def _lookup(self, table_name, code_point):
        spans = self._bounds[table_name]
        index = bisect.bisect_right(self._starts[table_name], code_point) - 1
        if index >= 0:
            start, end, name = spans[index]
            if start <= code_point <= end:
                return name
        return None

    def gcb(self, code_point):
        value = self._lookup("gcb", code_point)
        if value is not None:
            return value
        if HANGUL_SBASE <= code_point < HANGUL_SBASE + HANGUL_SCOUNT:
            # Derive LV/LVT: syllables without a trailing T are LV, with T are LVT.
            if (code_point - HANGUL_SBASE) % HANGUL_TCOUNT == 0:
                return "LV"
            return "LVT"
        return "Other"

    def incb(self, code_point):
        value = self._lookup("incb", code_point)
        return value if value is not None else "None"

    def is_extended_pictographic(self, code_point):
        ranges = self._pictographic
        index = bisect.bisect_right(ranges, (code_point, 0x110000)) - 1
        if index < 0:
            return False
        start, end = ranges[index]
        return start <= code_point <= end


def load_properties():
    with PROPERTY_PATH.open(encoding="utf-8") as handle:
        return PropertyTable(json.load(handle))


def _has_surrogate(text):
    return any(unicodedata.category(char) == "Cs" for char in text)


def _is_boundary(code_points, offset, properties):
    """Return True if a grapheme cluster boundary precedes code point ``offset``.

    Mirrors the reference algorithm in UAX #29 section 4.2: rules are evaluated
    in numeric order and the first match wins.
    """
    # GB1: break at start and GB2: break at end of text.
    if offset == 0 or offset == len(code_points):
        return True

    previous = properties.gcb(code_points[offset - 1])
    current = properties.gcb(code_points[offset])

    # GB3: do not break between CR and LF.
    if previous == "CR" and current == "LF":
        return False
    # GB4 and GB5: break after and before controls (CR, LF, Control).
    if previous in ("CR", "LF", "Control") or current in ("CR", "LF", "Control"):
        return True
    # GB6: L x (L | V | LV | LVT)
    if previous == "L" and current in ("L", "V", "LV", "LVT"):
        return False
    # GB7: (LV | V) x (V | T)
    if previous in ("LV", "V") and current in ("V", "T"):
        return False
    # GB8: (LVT | T) x T
    if previous in ("LVT", "T") and current == "T":
        return False
    # GB9: x (Extend | ZWJ)
    # GB9a: x SpacingMark
    # GB9b: Prepend x
    if current in ("Extend", "ZWJ", "SpacingMark") or previous == "Prepend":
        return False
    # GB9c: do not break within an Indic conjunct (InCB Linker/Consonant chain).
    if properties.incb(code_points[offset - 1]) == "Linker" \
            and properties.incb(code_points[offset]) in ("Linker", "Consonant"):
        scan = offset - 1
        while scan > 0 and properties.incb(code_points[scan - 1]) == "Linker":
            scan -= 1
        if scan > 0 and properties.incb(code_points[scan - 1]) == "Consonant":
            return False
    # GB11: \p{Extended_Pictographic} Extend* ZWJ x \p{Extended_Pictographic}
    if previous == "ZWJ" and properties.is_extended_pictographic(code_points[offset]):
        scan = offset - 1
        while scan > 0 and properties.gcb(code_points[scan - 1]) == "Extend":
            scan -= 1
        if scan > 0 and properties.is_extended_pictographic(code_points[scan - 1]):
            return False
    # GB12 and GB13: pair Regional_Indicators; count the RI run ending at prev.
    # An odd run length means prev starts a pair, so curr joins it; an even
    # length means prev closes a pair, so a new cluster starts here.
    if previous == "Regional_Indicator" and current == "Regional_Indicator":
        count = 1
        scan = offset - 2
        while scan >= 0 and properties.gcb(code_points[scan]) == "Regional_Indicator":
            count += 1
            scan -= 1
        if count % 2 == 1:
            return False
    # GB999: otherwise break.
    return True


def grapheme_clusters(text, properties):
    """Split text into extended grapheme clusters with span metadata."""
    code_points = [ord(char) for char in text]
    encoded = text.encode("utf-8")
    clusters = []
    start_cp = 0
    start_byte = 0
    for offset in range(1, len(code_points) + 1):
        if _is_boundary(code_points, offset, properties):
            cluster_text = text[start_cp:offset]
            end_byte = start_byte + len(cluster_text.encode("utf-8"))
            clusters.append({
                "text": cluster_text,
                "cp_start": start_cp,
                "cp_end": offset,
                "byte_start": start_byte,
                "byte_end": end_byte,
            })
            start_cp = offset
            start_byte = end_byte
    # Sanity check: byte spans must tile the whole UTF-8 encoding.
    if encoded and start_byte != len(encoded):
        raise PreviewError("BAD_FIXTURE")
    return clusters


def _valid_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _slice_clusters(clusters, operation):
    start = operation.get("start")
    end = operation.get("end")
    if start is not None and not _valid_int(start):
        raise PreviewError("INVALID_INDEX")
    if end is not None and not _valid_int(end):
        raise PreviewError("INVALID_INDEX")
    length = len(clusters)
    if start is None:
        start = 0
    elif start < 0:
        start = max(length + start, 0)
    else:
        start = min(start, length)
    if end is None:
        end = length
    elif end < 0:
        end = max(length + end, 0)
    else:
        end = min(end, length)
    if end <= start:
        return ""
    return "".join(cluster["text"] for cluster in clusters[start:end])


def _truncate(text, clusters, operation, properties):
    if "max_clusters" not in operation and "max_bytes" not in operation:
        raise PreviewError("INVALID_BUDGET")
    max_clusters = operation.get("max_clusters")
    max_bytes = operation.get("max_bytes")
    for budget in (max_clusters, max_bytes):
        if budget is not None and (not _valid_int(budget) or budget < 0):
            raise PreviewError("INVALID_BUDGET")
    ellipsis = operation.get("ellipsis", "")
    if not isinstance(ellipsis, str):
        raise PreviewError("INVALID_BUDGET")
    if _has_surrogate(ellipsis):
        raise PreviewError("SURROGATE")

    text_bytes = len(text.encode("utf-8"))
    within_clusters = max_clusters is None or len(clusters) <= max_clusters
    within_bytes = max_bytes is None or text_bytes <= max_bytes
    if within_clusters and within_bytes:
        return {"op": "truncate", "text": text, "truncated": False}

    ellipsis_clusters = grapheme_clusters(ellipsis, properties)
    ellipsis_bytes = len(ellipsis.encode("utf-8"))
    fits = (max_clusters is None or len(ellipsis_clusters) <= max_clusters) and \
           (max_bytes is None or ellipsis_bytes <= max_bytes)
    if not fits:
        ellipsis = ""
        ellipsis_clusters = []
        ellipsis_bytes = 0

    cluster_budget = None if max_clusters is None \
        else max_clusters - len(ellipsis_clusters)
    byte_budget = None if max_bytes is None else max_bytes - ellipsis_bytes

    prefix = []
    used_clusters = 0
    used_bytes = 0
    for cluster in clusters:
        cluster_bytes = cluster["byte_end"] - cluster["byte_start"]
        if cluster_budget is not None and used_clusters + 1 > cluster_budget:
            break
        if byte_budget is not None and used_bytes + cluster_bytes > byte_budget:
            break
        prefix.append(cluster["text"])
        used_clusters += 1
        used_bytes += cluster_bytes
    return {
        "op": "truncate",
        "text": "".join(prefix) + ellipsis,
        "truncated": True,
    }


def perform(clusters, text, operation, properties):
    if not isinstance(operation, dict):
        raise PreviewError("INVALID_OP")
    op = operation.get("op")
    if op == "split":
        return {"op": op, "clusters": clusters}
    if op == "count":
        return {"op": op, "count": len(clusters)}
    if op == "slice":
        return {"op": op, "text": _slice_clusters(clusters, operation)}
    if op == "truncate":
        return _truncate(text, clusters, operation, properties)
    raise PreviewError("INVALID_OP")


def replay(request):
    if not isinstance(request, dict) or not isinstance(request.get("operations"), list):
        raise PreviewError("BAD_FIXTURE")
    text = request.get("text")
    if not isinstance(text, str):
        raise PreviewError("INVALID_TEXT")
    if _has_surrogate(text):
        raise PreviewError("SURROGATE")
    try:
        properties = load_properties()
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise PreviewError("BAD_FIXTURE")
    clusters = grapheme_clusters(text, properties)
    results = []
    for operation in request["operations"]:
        results.append(perform(clusters, text, operation, properties))
    return {"results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit the JSON report")
    args = parser.parse_args()
    try:
        report = replay(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {"error": {"code": "BAD_FIXTURE"}}
    except PreviewError as error:
        report = {"error": {"code": str(error)}}
    print(json.dumps(report, ensure_ascii=False))
    return int("error" in report)
