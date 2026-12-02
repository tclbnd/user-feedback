"""Basic whitespace-based tokenizer prototype."""


class BpeError(ValueError):
    """Raised on tokenizer errors."""


def bytes_to_unicode():
    """Return ASCII identity mapping for printable characters."""
    return {b: chr(b) for b in range(32, 127)}


class ByteLevelBPE:
    """Whitespace word-lookup tokenizer prototype."""

    def __init__(self, vocab, merges=None, special_tokens=None, split_mode="gpt2_ascii"):
        if not isinstance(vocab, dict) or not vocab:
            raise BpeError("vocab must be a non-empty object")
        self.vocab = dict(vocab)
        self.decoder = {v: k for k, v in vocab.items()}
        self.merges = list(merges or [])
        self.special_tokens = dict(special_tokens or {})
        self.split_mode = split_mode
        self.byte_encoder = bytes_to_unicode()

    def encode(self, text, allowed_special="none", disallowed_special="raise"):
        if not isinstance(text, str):
            raise BpeError("text must be a string")
        ids, tokens = [], []
        for piece in text.split():
            if piece in self.vocab:
                ids.append(self.vocab[piece])
                tokens.append(piece)
            else:
                for ch in piece:
                    if ch not in self.vocab:
                        raise BpeError(f"unknown symbol: {ch!r}")
                    ids.append(self.vocab[ch])
                    tokens.append(ch)
        return ids, tokens

    def decode(self, ids, errors="replace"):
        pieces = []
        for tid in ids:
            if tid not in self.decoder:
                raise BpeError(f"unknown token id: {tid}")
            pieces.append(self.decoder[tid])
        text = "".join(pieces)
        return text, len(text.encode("utf-8"))

    def chat_budget(self, op):
        messages = op.get("messages", [])
        tpm = op.get("tokens_per_message", 3)
        tpn = op.get("tokens_per_name", 1)
        primer = op.get("reply_primer", 3)
        msg_tokens = []
        last_content = ""
        for msg in messages:
            r_ids, _ = self.encode(msg["role"])
            c_ids, _ = self.encode(msg["content"])
            n_cost = (tpn + len(self.encode(msg["name"])[0])) if msg.get("name") else 0
            msg_tokens.append(tpm + len(r_ids) + len(c_ids) + n_cost)
            last_content = msg["content"]
        return {
            "op": "chat_budget",
            "total_tokens": sum(msg_tokens) + primer,
            "kept_count": len(messages),
            "dropped_indices": [],
            "truncated": False,
            "last_content": last_content,
            "messages_tokens": msg_tokens,
        }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        tok = ByteLevelBPE(
            case.get("vocab"), case.get("merges"),
            case.get("special_tokens"), case.get("split_mode", "gpt2_ascii"),
        )
        results = []
        for op in case.get("operations", []):
            kind = op["op"]
            if kind == "encode":
                ids, toks = tok.encode(op["text"], op.get("allowed_special", "none"), op.get("disallowed_special", "raise"))
                results.append({"op": "encode", "ids": ids, "tokens": toks, "token_count": len(ids), "byte_count": len(op["text"].encode("utf-8"))})
            elif kind == "decode":
                text, bcnt = tok.decode(op["ids"], op.get("errors", "replace"))
                results.append({"op": "decode", "text": text, "byte_count": bcnt})
            elif kind == "chat_budget":
                results.append(tok.chat_budget(op))
            elif kind == "byte_map_check":
                raw = op["bytes"]
                results.append({"op": "byte_map_check", "mapped": {str(b): tok.byte_encoder.get(b, "") for b in raw}, "bijection_size": len(tok.byte_encoder)})
            else:
                raise BpeError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except BpeError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
