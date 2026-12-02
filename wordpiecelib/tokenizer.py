"""Simple whitespace-based tokenizer prototype."""


class WordPieceError(ValueError):
    """Raised on tokenizer configuration or runtime errors."""


class BasicTokenizer:
    """Whitespace splitter prototype."""

    def __init__(self, do_lower_case=True, strip_accents=None, tokenize_chinese_chars=True, never_split=None):
        self.do_lower_case = do_lower_case
        self.strip_accents = strip_accents
        self.tokenize_chinese_chars = tokenize_chinese_chars
        self.never_split = list(never_split or [])

    def tokenize(self, text):
        if not isinstance(text, str):
            raise WordPieceError("text must be a string")
        tokens, offsets = [], []
        cursor = 0
        for piece in text.split(" "):
            if not piece:
                cursor += 1
                continue
            start = text.find(piece, cursor)
            end = start + len(piece)
            cursor = end
            tok = piece.lower() if self.do_lower_case else piece
            tokens.append(tok)
            offsets.append([start, end])
        return tokens, offsets


class WordPieceTokenizer:
    """Whole-word dictionary lookup prototype."""

    def __init__(self, vocab, unk_token="[UNK]", max_input_chars_per_word=100, subword_prefix="##"):
        self.vocab = dict(vocab)
        self.unk_token = unk_token
        self.max_input_chars_per_word = max_input_chars_per_word
        self.subword_prefix = subword_prefix

    def tokenize_word(self, word):
        if word in self.vocab:
            return [word]
        return [self.unk_token]


class BertTokenizer:
    """Minimal whole-word lookup tokenizer prototype."""

    def __init__(
        self,
        vocab,
        do_lower_case=True,
        strip_accents=None,
        tokenize_chinese_chars=True,
        max_input_chars_per_word=100,
        subword_prefix="##",
        unk_token="[UNK]",
        cls_token="[CLS]",
        sep_token="[SEP]",
        pad_token="[PAD]",
        never_split=None,
    ):
        if not isinstance(vocab, dict) or not vocab:
            raise WordPieceError("vocab must be a non-empty object")
        self.vocab = dict(vocab)
        self.id_to_token = {v: k for k, v in vocab.items()}
        self.unk_token = unk_token
        self.cls_token = cls_token
        self.sep_token = sep_token
        self.pad_token = pad_token
        self.subword_prefix = subword_prefix
        self.never_split = list(never_split or [])
        self.basic = BasicTokenizer(
            do_lower_case=do_lower_case,
            strip_accents=strip_accents,
            tokenize_chinese_chars=tokenize_chinese_chars,
            never_split=self.never_split,
        )
        self.wordpiece = WordPieceTokenizer(
            self.vocab,
            unk_token=unk_token,
            max_input_chars_per_word=max_input_chars_per_word,
            subword_prefix=subword_prefix,
        )

    def basic_tokenize(self, text):
        return self.basic.tokenize(text)

    def tokenize(self, text):
        raw_tokens, raw_offsets = self.basic.tokenize(text)
        tokens, ids, offsets = [], [], []
        unk_count = 0
        for tok, off in zip(raw_tokens, raw_offsets):
            for sub in self.wordpiece.tokenize_word(tok):
                tokens.append(sub)
                ids.append(self.vocab.get(sub, 0))
                offsets.append(off)
                if sub == self.unk_token:
                    unk_count += 1
        return tokens, ids, offsets, unk_count

    def encode_pair(
        self,
        text_a,
        text_b=None,
        max_length=None,
        truncation="longest_first",
        add_special_tokens=True,
        pad_to_max_length=False,
    ):
        toks_a, ids_a, offs_a, _ = self.tokenize(text_a)
        tokens = ([self.cls_token] if add_special_tokens else []) + toks_a
        ids = ([self.vocab.get(self.cls_token, 0)] if add_special_tokens else []) + ids_a
        offsets = ([[0, 0]] if add_special_tokens else []) + offs_a
        if text_b is not None:
            toks_b, ids_b, offs_b, _ = self.tokenize(text_b)
            tokens += toks_b
            ids += ids_b
            offsets += offs_b
        if add_special_tokens:
            tokens.append(self.sep_token)
            ids.append(self.vocab.get(self.sep_token, 0))
            offsets.append([0, 0])
        return {
            "op": "encode_pair",
            "tokens": tokens,
            "ids": ids,
            "token_type_ids": [0] * len(tokens),
            "attention_mask": [1] * len(tokens),
            "offsets": offsets,
            "num_truncated_tokens": 0,
        }

    def decode(self, ids, skip_special_tokens=False):
        toks = []
        for tid in ids:
            if tid not in self.id_to_token:
                raise WordPieceError(f"unknown token id: {tid}")
            toks.append(self.id_to_token[tid])
        return toks, " ".join(toks)


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise WordPieceError("case must be an object with an operations list")
        tok = BertTokenizer(
            vocab=case.get("vocab"),
            do_lower_case=case.get("do_lower_case", True),
            strip_accents=case.get("strip_accents", None),
            tokenize_chinese_chars=case.get("tokenize_chinese_chars", True),
            max_input_chars_per_word=case.get("max_input_chars_per_word", 100),
            subword_prefix=case.get("subword_prefix", "##"),
            unk_token=case.get("unk_token", "[UNK]"),
            cls_token=case.get("cls_token", "[CLS]"),
            sep_token=case.get("sep_token", "[SEP]"),
            pad_token=case.get("pad_token", "[PAD]"),
            never_split=case.get("never_split", []),
        )
        results = []
        for op in case["operations"]:
            kind = op["op"]
            if kind == "basic_tokenize":
                btoks, boffs = tok.basic_tokenize(op["text"])
                results.append({"op": "basic_tokenize", "tokens": btoks, "offsets": boffs})
            elif kind == "tokenize":
                ttoks, tids, toffs, unks = tok.tokenize(op["text"])
                results.append({"op": "tokenize", "tokens": ttoks, "ids": tids, "offsets": toffs, "unk_count": unks})
            elif kind == "encode_pair":
                results.append(tok.encode_pair(
                    text_a=op["text_a"],
                    text_b=op.get("text_b", None),
                    max_length=op.get("max_length", None),
                    truncation=op.get("truncation", "longest_first"),
                    add_special_tokens=op.get("add_special_tokens", True),
                    pad_to_max_length=op.get("pad_to_max_length", False),
                ))
            elif kind == "decode":
                dtoks, dtext = tok.decode(op["ids"], op.get("skip_special_tokens", False))
                results.append({"op": "decode", "tokens": dtoks, "text": dtext})
            else:
                raise WordPieceError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except WordPieceError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
