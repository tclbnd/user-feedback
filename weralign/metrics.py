"""ASR evaluation engine (WER / CER / MER / WIP / WIL) per NIST SCLITE and
Morris et al. 2004.

The engine performs mixed Chinese/Latin normalization, deterministic minimum
edit-distance alignment, corpus-level (micro-averaged) metric computation,
confusion-frequency collection and diagnostics.
"""

import unicodedata

# Han ideograph ranges used to split CJK text into independent character
# tokens for ``unit="word"`` (mixed Chinese/Latin tokenization).
_HAN_RANGES = (
    (0x3400, 0x4DBF),   # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0xF900, 0xFAFF),   # CJK Compatibility Ideographs
    (0x20000, 0x2FA1F),  # CJK Unified Ideographs Extension B and beyond
    (0x30000, 0x323AF),  # CJK Unified Ideographs Extension G/H
)


def _is_han(ch):
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _HAN_RANGES)


def _strip_marks(text):
    """Remove combining diacritical marks via NFD decomposition."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _normalize_text(text, strip_diacritics):
    """Lowercase, optionally strip diacritics and turn punctuation/symbols
    (Unicode categories ``P*``/``S*``) into separating whitespace."""
    text = text.lower()
    if strip_diacritics:
        text = _strip_marks(text)
    out = []
    for ch in text:
        if unicodedata.category(ch)[0] in ("P", "S"):
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _canon(text, normalize, strip_diacritics):
    """Canonical form used for case-insensitive filler matching."""
    text = text.lower()
    if normalize and strip_diacritics:
        text = _strip_marks(text)
    return text


def _tokenize(text, unit, normalize, strip_diacritics, filler_keys):
    """Tokenize text into word or character units.

    ``unit="word"`` yields runs of Latin/digit (non-Han, non-space) tokens plus
    one token per independent Han character.  ``unit="char"`` drops whitespace
    and yields one token per remaining character.
    """
    if normalize:
        text = _normalize_text(text, strip_diacritics)

    if unit == "char":
        # Character units drop whitespace and are never filler-filtered.
        return [ch for ch in text if not ch.isspace()]

    tokens = []
    buf = []
    for ch in text:
        if ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        elif _is_han(ch):
            if buf:
                tokens.append("".join(buf))
                buf = []
            tokens.append(ch)
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))

    if filler_keys:
        tokens = [
            tok
            for tok in tokens
            if _canon(tok, normalize, strip_diacritics) not in filler_keys
        ]
    return tokens


def _align(ref, hyp):
    """Return a deterministic minimum edit-distance alignment as a list of
    ``(ref_token, hyp_token)`` pairs.

    ``None`` on either side denotes a deletion / insertion; equal pairs are
    hits and unequal pairs are substitutions.  Backtrace tie-breaking priority
    is ``equal/substitution > deletion > insertion``.
    """
    m, n = len(ref), len(hyp)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j - 1] + cost,
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
            )

    steps = []
    i, j = m, n
    while i > 0 or j > 0:
        diagonal_equal = (
            i > 0
            and j > 0
            and ref[i - 1] == hyp[j - 1]
            and dp[i][j] == dp[i - 1][j - 1]
        )
        diagonal_sub = i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1
        if diagonal_equal or diagonal_sub:
            steps.append((ref[i - 1], hyp[j - 1]))
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            steps.append((ref[i - 1], None))
            i -= 1
        elif j > 0 and dp[i][j] == dp[i][j - 1] + 1:
            steps.append((None, hyp[j - 1]))
            j -= 1
        else:  # pragma: no cover - unreachable for a valid Levenshtein table
            raise AssertionError("edit-distance backtrace got stuck")
    steps.reverse()
    return steps


def _count_steps(steps):
    """Count hits/substitutions/deletions/insertions from an alignment."""
    hits = subs = dels = ins = 0
    for ref_tok, hyp_tok in steps:
        if ref_tok is not None and hyp_tok is not None:
            if ref_tok == hyp_tok:
                hits += 1
            else:
                subs += 1
        elif ref_tok is not None:
            dels += 1
        else:
            ins += 1
    return hits, subs, dels, ins


def _round6(value):
    if value is None:
        return None
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0 else rounded


def _metrics(hits, subs, dels, ins, n_ref, n_hyp):
    """Compute WER/CER, MER, WIP and WIL (Morris et al. 2004).

    ``error_rate`` may be ``None`` when the reference has no tokens but the
    hypothesis does.  MER, WIP and WIL are defined per the README.
    """
    errors = subs + dels + ins
    if n_ref == 0:
        if n_hyp == 0:
            return 0.0, 0.0, 1.0, 0.0
        return None, 1.0, 0.0, 1.0

    error_rate = errors / n_ref
    mer = errors / (hits + subs + dels + ins)
    wip = (hits / n_ref) * (hits / n_hyp) if n_hyp > 0 else 0.0
    wil = 1.0 - wip
    return error_rate, mer, wip, wil


def evaluate_asr(unit, pairs, normalize=True, strip_diacritics=False, remove_fillers=None):
    """Evaluate one operation and return the report object."""
    filler_keys = set()
    for filler in remove_fillers or []:
        filler_keys.add(_canon(filler, normalize, strip_diacritics))

    per_utterance = []
    conf_subs = {}
    conf_dels = {}
    conf_ins = {}
    total_hits = total_subs = total_dels = total_ins = 0
    total_ref = total_hyp = 0
    any_empty_reference = False
    hallucination_risk = False

    for item in pairs:
        r_toks = _tokenize(
            item["reference"], unit, normalize, strip_diacritics, filler_keys
        )
        h_toks = _tokenize(
            item["hypothesis"], unit, normalize, strip_diacritics, filler_keys
        )
        steps = _align(r_toks, h_toks)
        hits, subs, dels, ins = _count_steps(steps)
        n_ref, n_hyp = len(r_toks), len(h_toks)

        for ref_tok, hyp_tok in steps:
            if ref_tok is not None and hyp_tok is not None:
                if ref_tok != hyp_tok:
                    key = (ref_tok, hyp_tok)
                    conf_subs[key] = conf_subs.get(key, 0) + 1
            elif ref_tok is not None:
                conf_dels[ref_tok] = conf_dels.get(ref_tok, 0) + 1
            else:
                conf_ins[hyp_tok] = conf_ins.get(hyp_tok, 0) + 1

        total_hits += hits
        total_subs += subs
        total_dels += dels
        total_ins += ins
        total_ref += n_ref
        total_hyp += n_hyp

        if n_ref == 0:
            any_empty_reference = True
        if ins >= 3 and ins > 2 * max(1, n_ref):
            hallucination_risk = True

        error_rate, _, _, _ = _metrics(hits, subs, dels, ins, n_ref, n_hyp)
        per_utterance.append(
            {
                "utt_id": item["utt_id"],
                "H": hits,
                "S": subs,
                "D": dels,
                "I": ins,
                "error_rate": _round6(error_rate),
            }
        )

    error_rate, mer, wip, wil = _metrics(
        total_hits, total_subs, total_dels, total_ins, total_ref, total_hyp
    )

    diagnostics = set()
    if any_empty_reference:
        diagnostics.add("EMPTY_REFERENCE")
    if hallucination_risk:
        diagnostics.add("HALLUCINATION_RISK")
    if total_ref > 0 and (total_dels / total_ref) > 0.3:
        diagnostics.add("HIGH_DELETION_RATE")

    substitutions = [
        {"ref": ref_tok, "hyp": hyp_tok, "count": count}
        for (ref_tok, hyp_tok), count in sorted(
            conf_subs.items(), key=lambda kv: (-kv[1], kv[0])
        )
    ]
    deletions = [
        {"token": tok, "count": count}
        for tok, count in sorted(conf_dels.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    insertions = [
        {"token": tok, "count": count}
        for tok, count in sorted(conf_ins.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "op": "evaluate",
        "unit": unit,
        "counts": {
            "H": total_hits,
            "S": total_subs,
            "D": total_dels,
            "I": total_ins,
        },
        "error_rate": _round6(error_rate),
        "mer": _round6(mer),
        "wip": _round6(wip),
        "wil": _round6(wil),
        "substitutions": substitutions,
        "deletions": deletions,
        "insertions": insertions,
        "per_utterance": per_utterance,
        "diagnostics": sorted(diagnostics),
    }


def run_scenario(operations):
    return [
        evaluate_asr(
            item["unit"],
            item["pairs"],
            normalize=item.get("normalize", True),
            strip_diacritics=item.get("strip_diacritics", False),
            remove_fillers=item.get("remove_fillers"),
        )
        for item in operations
    ]
