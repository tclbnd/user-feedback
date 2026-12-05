"""Baseline tokenizer offset aligner with naive string-search offset recovery."""

import unicodedata


class TokAligner:
    def __init__(self, vocab, continuing_prefix="##", unk_token="[UNK]"):
        self.vocab = set(vocab)
        self.prefix = continuing_prefix
        self.unk = unk_token

    def tokenize(self, text, nfkc=False, strip_accents=False, lowercase=False, add_special_tokens=False):
        norm = text
        if nfkc:
            norm = unicodedata.normalize("NFKC", norm)
        if strip_accents:
            norm = "".join(c for c in unicodedata.normalize("NFD", norm) if unicodedata.category(c) != "Mn")
        if lowercase:
            norm = norm.lower()

        tokens = []
        if add_special_tokens:
            tokens.append({"token": "[CLS]", "offset": [0, 0], "is_special": True})

        cursor = 0
        for word in norm.split():
            pos = text.lower().find(word, cursor) if lowercase else text.find(word, cursor)
            if pos == -1:
                pos = cursor
            start = 0
            while start < len(word):
                end = len(word)
                matched = None
                while end > start:
                    piece = word[start:end] if start == 0 else self.prefix + word[start:end]
                    if piece in self.vocab:
                        matched = piece
                        break
                    end -= 1
                if matched is None:
                    tokens.append({"token": self.unk, "offset": [pos + start, pos + len(word)], "is_special": False})
                    break
                tokens.append({"token": matched, "offset": [pos + start, pos + end], "is_special": False})
                start = end
            cursor = pos + len(word)

        if add_special_tokens:
            tokens.append({"token": "[SEP]", "offset": [0, 0], "is_special": True})
        return {"op": "tokenize", "tokens": tokens}

    def align_entities(self, text, entities, scheme, nfkc=False, strip_accents=False, lowercase=False, add_special_tokens=False, overlap_policy="strict"):
        tok_res = self.tokenize(text, nfkc=nfkc, strip_accents=strip_accents, lowercase=lowercase, add_special_tokens=add_special_tokens)
        tokens = tok_res["tokens"]
        tags = ["SPECIAL" if t["is_special"] else "O" for t in tokens]
        for ent in entities:
            es, ee, lbl = ent["start"], ent["end"], ent["label"]
            hit = [
                i for i, t in enumerate(tokens)
                if not t["is_special"] and t["offset"][0] >= es and t["offset"][1] <= ee
            ]
            for j, idx in enumerate(hit):
                tags[idx] = f"B-{lbl}" if j == 0 else f"I-{lbl}"
        return {"op": "align_entities", "tokens": tokens, "tags": tags, "issues": []}

    def decode_tags(self, text, offsets, tags, scheme):
        entities = []
        cur = None
        for idx, (off, tag) in enumerate(zip(offsets, tags)):
            if tag in ("O", "SPECIAL"):
                if cur is not None:
                    entities.append(cur)
                    cur = None
                continue
            prefix, lbl = tag.split("-", 1)
            if prefix in ("B", "S"):
                if cur is not None:
                    entities.append(cur)
                cur = {"start": off[0], "end": off[1], "label": lbl, "text": text[off[0]:off[1]]}
                if prefix == "S":
                    entities.append(cur)
                    cur = None
            else:
                if cur is not None:
                    cur["end"] = off[1]
                    cur["text"] = text[cur["start"]:cur["end"]]
        if cur is not None:
            entities.append(cur)
        return {"op": "decode_tags", "entities": entities, "issues": []}


def run_scenario(vocab, continuing_prefix, unk_token, operations):
    eng = TokAligner(vocab, continuing_prefix=continuing_prefix, unk_token=unk_token)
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
            out.append(eng.decode_tags(item["text"], item["offsets"], item["tags"], item["scheme"]))
    return out
