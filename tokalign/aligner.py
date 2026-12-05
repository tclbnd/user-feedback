"""Unicode-aware tokenizer offset tracking and BIO/BIOES alignment diagnostics.

The normalization pipeline never relies on string search to recover offsets:
every normalized character carries the original ``[start, end)`` span it was
derived from, so length-changing mappings (NFKC ligature expansion, combining
mark folding, case-mapping expansion such as ``İ`` -> ``i`` + ``\\u0307``)
keep exact offsets back into the source text.
"""

import string
import unicodedata

# ASCII punctuation set (all such chars are also Unicode category P*).
_ASCII_PUNCT = frozenset(string.punctuation)


def _is_punct(ch):
    """True for Unicode punctuation (category ``P*``) or ASCII punctuation."""
    return unicodedata.category(ch).startswith("P") or ch in _ASCII_PUNCT


def _is_cjk(ch):
    """True for CJK unified ideographs in the basic block U+4E00..U+9FFF."""
    return "一" <= ch <= "鿿"


def normalize_with_offsets(text, nfkc=False, strip_accents=False, lowercase=False):
    """Run the fixed pipeline ``nfkc -> strip_accents -> lowercase``.

    Returns a list of ``(char, orig_start, orig_end)`` triples.  Every output
    character inherits the original span of the source group it came from,
    even when one source code point expands to several characters (or several
    code points fold into one).
    """
    units = [(ch, idx, idx + 1) for idx, ch in enumerate(text)]

    if nfkc:
        # Group each base character with the run of combining marks (Mn)
        # immediately following it and apply NFKC to the whole group, so a
        # ligature expansion and a base+mark composition share one span.
        grouped = []
        i = 0
        n = len(units)
        while i < n:
            j = i + 1
            while j < n and unicodedata.category(units[j][0]) == "Mn":
                j += 1
            orig_start = units[i][1]
            orig_end = units[j - 1][2]
            for out_ch in unicodedata.normalize("NFKC", text[orig_start:orig_end]):
                grouped.append((out_ch, orig_start, orig_end))
            i = j
        units = grouped

    if strip_accents:
        # NFD each (already grouped) character and drop combining marks;
        # surviving characters keep the span of their source group.
        kept = []
        for ch, orig_start, orig_end in units:
            for decomposed in unicodedata.normalize("NFD", ch):
                if unicodedata.category(decomposed) != "Mn":
                    kept.append((decomposed, orig_start, orig_end))
        units = kept

    if lowercase:
        # str.lower() may expand one char into several (e.g. U+0130 -> "i" +
        # U+0307); every expansion character inherits the original span.
        lowered = []
        for ch, orig_start, orig_end in units:
            for out_ch in ch.lower():
                lowered.append((out_ch, orig_start, orig_end))
        units = lowered

    return units


def pretokenize(units):
    """Split normalized units into pre-tokens.

    Whitespace is skipped as a delimiter; Unicode punctuation and CJK
    ideographs each become a standalone pre-token, while runs of any other
    characters form a single pre-token.  Returns ``(units, start, end)``
    triples with offsets into the original text.
    """
    pretokens = []
    i = 0
    n = len(units)
    while i < n:
        ch = units[i][0]
        if ch.isspace():
            i += 1
            continue
        if _is_punct(ch) or _is_cjk(ch):
            pretokens.append((units[i:i + 1], units[i][1], units[i][2]))
            i += 1
            continue
        j = i
        while j < n:
            cur = units[j][0]
            if cur.isspace() or _is_punct(cur) or _is_cjk(cur):
                break
            j += 1
        pretokens.append((units[i:j], units[i][1], units[j - 1][2]))
        i = j
    return pretokens


class TokAligner:
    def __init__(self, vocab, continuing_prefix="##", unk_token="[UNK]"):
        self.vocab = set(vocab)
        self.prefix = continuing_prefix
        self.unk = unk_token

    # ------------------------------------------------------------------
    # tokenization
    # ------------------------------------------------------------------
    def _wordpiece(self, units):
        """Greedy longest-prefix WordPiece over one pre-token.

        A failure at any position falls the *whole* pre-token back to a single
        ``unk_token`` covering the pre-token's full original span.
        """
        chars = "".join(u[0] for u in units)
        whole_start = units[0][1]
        whole_end = units[-1][2]
        pieces = []
        start = 0
        n = len(chars)
        while start < n:
            end = n
            matched = None
            while end > start:
                sub = chars[start:end]
                candidate = sub if start == 0 else self.prefix + sub
                if candidate in self.vocab:
                    matched = (candidate, units[start][1], units[end - 1][2])
                    break
                end -= 1
            if matched is None:
                return [{
                    "token": self.unk,
                    "offset": [whole_start, whole_end],
                    "is_special": False,
                }]
            pieces.append({
                "token": matched[0],
                "offset": [matched[1], matched[2]],
                "is_special": False,
            })
            start = end
        return pieces

    def tokenize(self, text, nfkc=False, strip_accents=False, lowercase=False,
                 add_special_tokens=False):
        units = normalize_with_offsets(
            text, nfkc=nfkc, strip_accents=strip_accents, lowercase=lowercase,
        )
        tokens = []
        if add_special_tokens:
            tokens.append({"token": "[CLS]", "offset": [0, 0], "is_special": True})

        for piece_units, _start, _end in pretokenize(units):
            tokens.extend(self._wordpiece(piece_units))

        if add_special_tokens:
            tokens.append({"token": "[SEP]", "offset": [0, 0], "is_special": True})
        return {"op": "tokenize", "tokens": tokens}

    # ------------------------------------------------------------------
    # forward entity alignment
    # ------------------------------------------------------------------
    def align_entities(self, text, entities, scheme, nfkc=False,
                       strip_accents=False, lowercase=False,
                       add_special_tokens=False, overlap_policy="strict"):
        tok_res = self.tokenize(
            text, nfkc=nfkc, strip_accents=strip_accents, lowercase=lowercase,
            add_special_tokens=add_special_tokens,
        )
        tokens = tok_res["tokens"]
        tags = ["SPECIAL" if t["is_special"] else "O" for t in tokens]
        issues = []

        # Phase 1: validate spans and reject out-of-bounds entities, then
        # sort the surviving entities by (start, end) and reject overlaps.
        # Indices always refer to the original entity list.
        valid = []  # (orig_index, start, end, label)
        for idx, ent in enumerate(entities):
            e_start, e_end, label = ent["start"], ent["end"], ent["label"]
            if e_start < 0 or e_end > len(text) or e_start >= e_end:
                issues.append({
                    "code": "OUT_OF_BOUNDS",
                    "index": idx,
                    "detail": (
                        f"entity {idx} [{e_start},{e_end}) is outside text "
                        f"bounds [0,{len(text)})"
                    ),
                })
                continue
            valid.append((idx, e_start, e_end, label))

        accepted = []
        prev_end = None
        for idx, e_start, e_end, label in sorted(valid, key=lambda x: (x[1], x[2])):
            if prev_end is not None and e_start < prev_end:
                issues.append({
                    "code": "OVERLAPPING_ENTITIES",
                    "index": idx,
                    "detail": (
                        f"entity {idx} [{e_start},{e_end}) overlaps an earlier "
                        f"entity ending at {prev_end}"
                    ),
                })
                continue
            accepted.append((idx, e_start, e_end, label))
            prev_end = e_end

        # Phase 2: match non-special tokens and assign tags.
        occupied = set()
        for idx, e_start, e_end, label in accepted:
            hits = []
            for tok_idx, tok in enumerate(tokens):
                if tok["is_special"]:
                    continue
                t_start, t_end = tok["offset"]
                if overlap_policy == "strict":
                    geometric_match = t_start >= e_start and t_end <= e_end
                else:  # partial: any real overlap
                    geometric_match = t_start < e_end and t_end > e_start
                if not geometric_match:
                    continue
                if tok_idx in occupied:
                    issues.append({
                        "code": "TOKEN_CONFLICT",
                        "index": tok_idx,
                        "detail": (
                            f"token {tok_idx} [{t_start},{t_end}) already "
                            f"assigned to an earlier entity; cannot assign to "
                            f"entity {idx} [{e_start},{e_end}) label '{label}'"
                        ),
                    })
                    continue
                occupied.add(tok_idx)
                hits.append(tok_idx)

            if not hits:
                issues.append({
                    "code": "UNMATCHED_ENTITY",
                    "index": idx,
                    "detail": (
                        f"entity {idx} [{e_start},{e_end}) label '{label}' "
                        f"matched no token under policy '{overlap_policy}'"
                    ),
                })
                continue

            if scheme == "BIO":
                for n, tok_idx in enumerate(hits):
                    tags[tok_idx] = f"B-{label}" if n == 0 else f"I-{label}"
            else:  # BIOES
                if len(hits) == 1:
                    tags[hits[0]] = f"S-{label}"
                else:
                    tags[hits[0]] = f"B-{label}"
                    for tok_idx in hits[1:-1]:
                        tags[tok_idx] = f"I-{label}"
                    tags[hits[-1]] = f"E-{label}"

            covered_start = tokens[hits[0]]["offset"][0]
            covered_end = tokens[hits[-1]]["offset"][1]
            if covered_start != e_start or covered_end != e_end:
                issues.append({
                    "code": "MISALIGNED_BOUNDARY",
                    "index": idx,
                    "detail": (
                        f"entity {idx} [{e_start},{e_end}) label '{label}' is "
                        f"only covered by [{covered_start},{covered_end})"
                    ),
                })

        return {
            "op": "align_entities",
            "tokens": tokens,
            "tags": tags,
            "issues": issues,
        }

    # ------------------------------------------------------------------
    # reverse tag decoding
    # ------------------------------------------------------------------
    def decode_tags(self, text, offsets, tags, scheme):
        entities = []
        issues = []
        cur = None

        def _new_entity(idx, label):
            off = offsets[idx]
            return {
                "start": off[0],
                "end": off[1],
                "label": label,
                "text": text[off[0]:off[1]],
            }

        def _close_active(idx, reason):
            """Close an open entity, recording an illegal BIOES transition."""
            nonlocal cur
            if cur is None:
                return
            if scheme == "BIOES":
                issues.append({
                    "code": "ILLEGAL_TRANSITION",
                    "index": idx,
                    "detail": (
                        f"unclosed entity '{cur['label']}' force-closed at "
                        f"token {idx}: {reason}"
                    ),
                })
            entities.append(cur)
            cur = None

        for idx, tag in enumerate(tags):
            if tag == "SPECIAL":
                # Special tokens are skipped without affecting entity state.
                continue

            if tag == "O":
                if cur is not None:
                    _close_active(idx, "O tag interrupts open entity")
                continue

            if "-" not in tag:
                if cur is not None:
                    _close_active(idx, f"malformed tag '{tag}'")
                issues.append({
                    "code": "ILLEGAL_TRANSITION",
                    "index": idx,
                    "detail": f"malformed tag '{tag}' at token {idx}",
                })
                continue

            prefix, label = tag.split("-", 1)
            if prefix not in ("B", "I", "E", "S") or not label:
                if cur is not None:
                    _close_active(idx, f"malformed tag '{tag}'")
                issues.append({
                    "code": "ILLEGAL_TRANSITION",
                    "index": idx,
                    "detail": f"malformed tag '{tag}' at token {idx}",
                })
                continue

            if prefix in ("I", "E"):
                if cur is None or cur["label"] != label:
                    if cur is not None:
                        _close_active(
                            idx,
                            f"{prefix}-{label} does not continue active entity",
                        )
                    issues.append({
                        "code": "ILLEGAL_TRANSITION",
                        "index": idx,
                        "detail": (
                            f"{prefix}-{label} at token {idx} has no matching "
                            f"active entity"
                        ),
                    })
                    # Recover by treating the current token as a new start.
                    cur = _new_entity(idx, label)
                    if prefix == "E":
                        entities.append(cur)
                        cur = None
                else:
                    cur["end"] = offsets[idx][1]
                    cur["text"] = text[cur["start"]:cur["end"]]
                    if prefix == "E":
                        entities.append(cur)
                        cur = None
                continue

            # prefix is B or S: a new entity starts here.
            if cur is not None:
                _close_active(
                    idx, f"{prefix}-{label} opens a new entity before close",
                )
            cur = _new_entity(idx, label)
            if prefix == "S":
                entities.append(cur)
                cur = None

        if cur is not None:
            last = len(tags) - 1
            if scheme == "BIOES":
                issues.append({
                    "code": "ILLEGAL_TRANSITION",
                    "index": last,
                    "detail": (
                        f"entity '{cur['label']}' remains unclosed at end of "
                        f"sequence"
                    ),
                })
            entities.append(cur)

        return {"op": "decode_tags", "entities": entities, "issues": issues}


def run_scenario(vocab, continuing_prefix, unk_token, operations):
    eng = TokAligner(
        vocab, continuing_prefix=continuing_prefix, unk_token=unk_token,
    )
    out = []
    for item in operations:
        op = item["op"]
        if op == "tokenize":
            out.append(eng.tokenize(
                item["text"],
                nfkc=item.get("nfkc", False),
                strip_accents=item.get("strip_accents", False),
                lowercase=item.get("lowercase", False),
                add_special_tokens=item.get("add_special_tokens", False),
            ))
        elif op == "align_entities":
            out.append(eng.align_entities(
                item["text"],
                item["entities"],
                item["scheme"],
                nfkc=item.get("nfkc", False),
                strip_accents=item.get("strip_accents", False),
                lowercase=item.get("lowercase", False),
                add_special_tokens=item.get("add_special_tokens", False),
                overlap_policy=item.get("overlap_policy", "strict"),
            ))
        elif op == "decode_tags":
            out.append(eng.decode_tags(
                item["text"], item["offsets"], item["tags"], item["scheme"],
            ))
    return out
