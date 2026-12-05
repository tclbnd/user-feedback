"""RAG citation grounding auditor.

Implements sentence splitting with abbreviation/version-aware sentence
punctuation handling, CommonMark code regions that are immune to citation
parsing, IEEE-style bracket citation parsing with composite ranges,
token-support verification against source texts, out-of-range / hallucinated
citation detection and first-use renumbering with adjacent-group merging.
"""
from __future__ import annotations

import re
import unicodedata


class CiteSchemaError(ValueError):
    """Raised when sources, answer, or threshold schema is invalid."""


STOPWORDS = frozenset(
    "the a an is are was were be to of and in on for with by as at it "
    "this that".split()
)
SENTENCE_END = ".!?。！？"
CJK_RE = re.compile(r"[一-鿿]")
TOKEN_RE = re.compile(r"[a-z0-9]+")
# A bracket is only a citation candidate when its content is made up of
# digits, commas, hyphens and whitespace (the audit spec only recognises
# this restricted bracket shape).
CITE_INNER_RE = re.compile(r"[0-9,\s-]*\Z")
ITEM_RE = re.compile(r"\A\s*(\d+)\s*(?:-\s*(\d+)\s*)?\Z")
# Common English abbreviations whose internal periods must not split a claim.
ABBREVIATION_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:Dr|Mr|Mrs|Ms|Prof|Inc|Ltd|etc|vs)\.",
        r"\be\.g\.",
        r"\bi\.e\.",
    )
]


# ---------------------------------------------------------------------------
# Code region detection (CommonMark 0.31 fenced blocks and inline code)
# ---------------------------------------------------------------------------

def _build_code_mask(text: str):
    """Return (mask, fence_spans).

    ``mask[i]`` is True when character ``i`` belongs to a fenced code block
    (including its opening/closing fences) or an inline code span.
    ``fence_spans`` lists (start, end) offsets of complete fenced blocks so
    the sentence splitter can skip their contents wholesale.
    """
    n = len(text)
    mask = bytearray(n)
    fence_spans = []

    # Fenced code blocks: a fence is ``` or ~~~ (at least three marker
    # chars), optionally indented by 0-3 spaces, followed by optional info.
    line_start = 0
    while line_start < n:
        line_end = text.find("\n", line_start)
        if line_end == -1:
            line_end = n
        m = re.match(r" {0,3}(`{3,}|~{3,})[^\n]*", text[line_start:line_end])
        if m:
            fence = m.group(1)
            marker = fence[0]
            size = len(fence)
            close_re = re.compile(
                r"^ {0,3}" + re.escape(marker) + "{" + str(size) + r",}[ \t]*$"
            )
            search = line_end + 1
            close_end = None
            while search < n:
                next_end = text.find("\n", search)
                if next_end == -1:
                    next_end = n
                if close_re.match(text[search:next_end]):
                    close_end = next_end if next_end == n else next_end + 1
                    break
                search = next_end + 1
            if close_end is None:
                close_end = n
            for i in range(line_start, close_end):
                mask[i] = 1
            fence_spans.append((line_start, close_end))
            line_start = close_end
            continue
        line_start = line_end + 1

    # Inline code spans: matching runs of equal numbers of backticks.
    i = 0
    while i < n:
        if mask[i]:
            i += 1
            continue
        if text[i] == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            run_len = j - i
            k = j
            while k < n and not mask[k]:
                if text[k] == "`":
                    e = k + 1
                    while e < n and text[e] == "`":
                        e += 1
                    if e - k == run_len:
                        for q in range(i, e):
                            mask[q] = 1
                        i = e
                        break
                    k = e
                else:
                    k += 1
            else:
                i = j
        else:
            i += 1
    return mask, fence_spans


# ---------------------------------------------------------------------------
# Citation scanning and parsing
# ---------------------------------------------------------------------------

def _scan_citations(text: str, mask) -> list[dict]:
    """Find every citation-shaped bracket outside code regions."""
    citations = []
    n = len(text)
    i = 0
    while i < n:
        if mask[i]:
            i += 1
            continue
        if text[i] == "[":
            close = text.find("]", i + 1)
            if close == -1:
                break
            inner = text[i + 1:close]
            if CITE_INNER_RE.match(inner) and "[" not in inner:
                nums, malformed = _parse_citation_items(inner)
                if not inner.strip():
                    # An empty bracket is a citation-shaped but empty item.
                    malformed = True
                citations.append(
                    {
                        "start": i,
                        "end": close + 1,
                        "raw": text[i:close + 1],
                        "nums": nums,
                        "malformed": malformed,
                    }
                )
                i = close + 1
                continue
        i += 1
    return citations


def _parse_citation_items(inner: str):
    """Parse the content of a citation bracket.

    Returns (expanded_numbers, malformed).  Numbers from well-formed items
    are still returned alongside a malformed flag so range expansion works
    for partially broken groups; zero / leading-zero / empty / reversed
    items make the whole bracket malformed.
    """
    nums = []
    malformed = False
    for part in inner.split(","):
        m = ITEM_RE.match(part)
        if not m:
            malformed = True
            continue
        first, second = m.group(1), m.group(2)
        if first[0] == "0":
            malformed = True
            continue
        lo = int(first)
        if second is None:
            nums.append(lo)
            continue
        if second[0] == "0":
            malformed = True
            continue
        hi = int(second)
        if hi < lo:
            malformed = True
            continue
        nums.extend(range(lo, hi + 1))
    return nums, malformed


# ---------------------------------------------------------------------------
# Sentence splitting
# ---------------------------------------------------------------------------

def _protected_periods(text: str, mask) -> set:
    """Offsets of periods that must not terminate a sentence."""
    protected = set()
    # A period flanked on both sides by digits belongs to a decimal / dotted
    # version sequence (e.g. both periods in "v3.2.1" are protected).
    for idx in range(1, len(text) - 1):
        if text[idx] == "." and text[idx - 1].isdigit() and text[idx + 1].isdigit():
            protected.add(idx)
    for rx in ABBREVIATION_RES:
        for m in rx.finditer(text):
            for idx, ch in enumerate(text[m.start():m.end()]):
                if ch == ".":
                    protected.add(m.start() + idx)
    return {p for p in protected if p < len(mask) and not mask[p]}


def _split_sentences(text: str, mask, fence_spans, citations, protected):
    """Split prose into claim sentence spans (start, end) on newlines and
    sentence-final punctuation, skipping fenced code block contents.

    A citation immediately following a sentence-final punctuation mark is
    attributed to the preceding sentence.
    """
    n = len(text)
    spans = []
    start = 0
    i = 0
    while i < n:
        if mask[i]:
            pair = next(
                (pair for pair in fence_spans if pair[0] <= i < pair[1]),
                None,
            )
            if pair is not None:
                fs, fe = pair
                if start < fs:
                    spans.append((start, fs))
                i = fe
                start = fe
                continue
            i += 1
            continue
        ch = text[i]
        if ch in "\r\n":
            if i > start:
                spans.append((start, i))
            start = i + 1
            i += 1
            continue
        if ch in SENTENCE_END and not (ch == "." and i in protected):
            j = i + 1
            # Consume every citation group immediately following the
            # punctuation (optionally separated by spaces/tabs) so they are
            # all attributed to this sentence.
            while True:
                k = j
                while k < n and text[k] in " \t":
                    k += 1
                attached = next(
                    (c for c in citations if c["start"] == k), None
                )
                if attached is None:
                    break
                j = attached["end"]
            spans.append((start, j))
            start = j
            i = j
            continue
        i += 1
    if start < n:
        spans.append((start, n))
    return [(a, b) for a, b in spans if text[a:b].strip()]


# ---------------------------------------------------------------------------
# Tokenisation and support
# ---------------------------------------------------------------------------

def _content_tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    tokens = TOKEN_RE.findall(normalized)
    tokens = [t for t in tokens if t not in STOPWORDS]
    tokens.extend(CJK_RE.findall(normalized))
    return tokens


def _support_ratio(claim_tokens, source_tokens) -> float:
    if not claim_tokens:
        return 0.0
    covered = set(source_tokens)
    hits = sum(1 for t in claim_tokens if t in covered)
    return round(hits / len(claim_tokens), 4)


# ---------------------------------------------------------------------------
# Renumbering
# ---------------------------------------------------------------------------

def _renumber(text: str, citations: list[dict], source_count: int):
    """Renumber citations by first-use order, merging adjacent groups."""
    mapping = {}
    for c in citations:
        if c["malformed"]:
            continue
        for num in c["nums"]:
            if 1 <= num <= source_count and num not in mapping:
                mapping[num] = len(mapping) + 1

    pieces = []
    pos = 0
    idx = 0
    total = len(citations)
    while idx < total:
        cur = citations[idx]
        pieces.append(text[pos:cur["start"]])
        group = [cur]
        gap_end = cur["end"]
        nxt = idx + 1
        while nxt < total:
            gap = text[gap_end:citations[nxt]["start"]]
            if gap.strip(" \t"):
                break
            group.append(citations[nxt])
            gap_end = citations[nxt]["end"]
            nxt += 1
        new_nums = sorted(
            {
                mapping[num]
                for c in group
                for num in c["nums"]
                if num in mapping
            }
        )
        pieces.append("[" + ", ".join(str(x) for x in new_nums) + "]")
        pos = gap_end
        idx = nxt
    pieces.append(text[pos:])
    return "".join(pieces)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def audit_citations(answer: str, sources: list[dict], min_support: float = 0.4) -> dict:
    if not isinstance(answer, str):
        raise CiteSchemaError("answer must be a string")
    if not isinstance(sources, list):
        raise CiteSchemaError("sources must be a list")
    if isinstance(min_support, bool) or not isinstance(min_support, (int, float)):
        raise CiteSchemaError("min_support must be a finite number in (0, 1]")
    min_support = float(min_support)
    if not (0.0 < min_support <= 1.0):
        raise CiteSchemaError("min_support must be a finite number in (0, 1]")

    seen_ids = set()
    for src in sources:
        if not isinstance(src, dict):
            raise CiteSchemaError("each source must be an object")
        sid = src.get("id")
        if not isinstance(sid, str) or not sid or sid in seen_ids:
            raise CiteSchemaError("source id must be a non-empty unique string")
        seen_ids.add(sid)
        if not isinstance(src.get("text", ""), str):
            raise CiteSchemaError("source text must be a string")
    source_count = len(sources)

    text = unicodedata.normalize("NFKC", answer)
    mask, fence_spans = _build_code_mask(text)
    citations = _scan_citations(text, mask)
    protected = _protected_periods(text, mask)
    spans = _split_sentences(text, mask, fence_spans, citations, protected)

    source_token_sets = [set(_content_tokens(s.get("text", ""))) for s in sources]
    merged_source_tokens = set()
    for toks in source_token_sets:
        merged_source_tokens |= toks

    malformed_raw = []
    out_of_range = set()
    used_ids = []
    claims = []

    for cstart, cend in spans:
        claim_cites = [c for c in citations if cstart <= c["start"] and c["end"] <= cend]
        cited = set()
        issues = []
        claim_malformed = False
        claim_oor = False
        for c in claim_cites:
            if c["malformed"]:
                claim_malformed = True
                if c["raw"] not in malformed_raw:
                    malformed_raw.append(c["raw"])
            for num in c["nums"]:
                if not 1 <= num <= source_count:
                    claim_oor = True
                    out_of_range.add(num)
                else:
                    cited.add(num)
                    sid = sources[num - 1]["id"]
                    if sid not in used_ids:
                        used_ids.append(sid)

        claim_text = text[cstart:cend].strip()
        claim_tokens = _content_tokens(claim_text)
        if not claim_tokens:
            # Sentences without content tokens do not count as claims.
            continue
        cited_sorted = sorted(cited)
        if cited_sorted:
            cited_token_set = set()
            for num in cited_sorted:
                cited_token_set |= source_token_sets[num - 1]
            support = _support_ratio(claim_tokens, cited_token_set)
        else:
            support = _support_ratio(claim_tokens, merged_source_tokens)

        if claim_malformed:
            issues.append("MALFORMED_CITATION")
        if claim_oor:
            issues.append("OUT_OF_RANGE")
        if not claim_cites:
            if claim_tokens:
                issues.append("MISSING_CITATION")
        elif support < min_support and not claim_malformed and not claim_oor:
            issues.append("UNSUPPORTED_CLAIM")
        issues.sort()

        grounded = (
            not claim_malformed
            and not claim_oor
            and bool(cited_sorted)
            and support >= min_support
        )
        claims.append(
            {
                "text": claim_text,
                "cited": cited_sorted,
                "support": support,
                "grounded": grounded,
                "issues": issues,
            }
        )

    for c in citations:
        if c["malformed"] and c["raw"] not in malformed_raw:
            malformed_raw.append(c["raw"])

    all_clean = not malformed_raw and not out_of_range
    all_grounded = all_clean and all(cl["grounded"] for cl in claims)
    renumbered = (
        _renumber(text, citations, source_count) if all_clean else None
    )

    return {
        "op": "audit",
        "all_grounded": all_grounded,
        "out_of_range": sorted(out_of_range),
        "malformed_citations": malformed_raw,
        "used_source_ids": used_ids,
        "renumbered_answer": renumbered,
        "claims": claims,
    }


def evaluate_case(payload: dict) -> dict:
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("name"), str)
        or not payload["name"].strip()
    ):
        raise CiteSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise CiteSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "audit":
            raise CiteSchemaError("unsupported op")
        if "answer" not in item or "sources" not in item:
            raise CiteSchemaError("audit operation requires answer and sources")
        results.append(
            audit_citations(
                item["answer"],
                item["sources"],
                item.get("min_support", 0.4),
            )
        )
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
