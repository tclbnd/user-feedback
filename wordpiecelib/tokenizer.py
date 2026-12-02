"""BERT-compatible WordPiece tokenizer, Unicode text cleaner, offset mapper,
and sequence-pair encoder.

The implementation follows the semantics of Google BERT's ``BasicTokenizer`` /
``WordpieceTokenizer`` (``tokenization.py``) together with the HuggingFace
``tokenizers`` sequence-pair / offset conventions documented in ``README.md``.
"""
import re
import unicodedata


class WordPieceError(ValueError):
    """Raised on tokenizer configuration or runtime errors."""


# Official BERT CJK code-point ranges (inclusive).
_CJK_RANGES = (
    (0x4E00, 0x9FFF),
    (0x3400, 0x4DBF),
    (0x20000, 0x2A6DF),
    (0x2A700, 0x2B73F),
    (0x2B740, 0x2B81F),
    (0x2B820, 0x2CEAF),
    (0xF900, 0xFAFF),
    (0x2F800, 0x2FA1F),
)

_CONTROL_CATEGORIES = frozenset(("Cc", "Cf", "Cn", "Co"))
_WHITESPACE_CHARS = frozenset((" ", "\t", "\n", "\r"))


def _is_whitespace(char):
    """Google BERT's ``_is_whitespace``."""
    return char in _WHITESPACE_CHARS or unicodedata.category(char) == "Zs"


def _is_control(char):
    """Google BERT's ``_is_control`` (tab/newline/CR are not controls here)."""
    if char in ("\t", "\n", "\r"):
        return False
    return unicodedata.category(char) in _CONTROL_CATEGORIES


def _is_discardable(char):
    """Characters removed outright during cleaning."""
    cp = ord(char)
    return cp == 0x0000 or cp == 0xFFFD or _is_control(char)


def _is_punctuation(char):
    """Google BERT's ``_is_punctuation``."""
    cp = ord(char)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return unicodedata.category(char).startswith("P")


def _is_chinese_char(cp):
    for low, high in _CJK_RANGES:
        if low <= cp <= high:
            return True
    return False


def _require_bool(name, value):
    if not isinstance(value, bool):
        raise WordPieceError(f"{name} must be a boolean")
    return value


def _require_text(name, value):
    if not isinstance(value, str):
        raise WordPieceError(f"{name} must be a string")
    return value


def _require_token(name, value):
    if not isinstance(value, str) or not value:
        raise WordPieceError(f"{name} must be a non-empty string")
    return value


class BasicTokenizer:
    """Unicode text cleaner and word splitter (Google BERT ``BasicTokenizer``).

    ``tokenize`` returns ``(tokens, offsets)`` where each offset is a
    ``[start, end)`` span in the *raw* input string.
    """

    def __init__(
        self,
        do_lower_case=True,
        strip_accents=None,
        tokenize_chinese_chars=True,
        never_split=None,
    ):
        self.do_lower_case = _require_bool("do_lower_case", do_lower_case)
        if strip_accents is None:
            self.strip_accents = self.do_lower_case
        else:
            self.strip_accents = _require_bool("strip_accents", strip_accents)
        self.tokenize_chinese_chars = _require_bool(
            "tokenize_chinese_chars", tokenize_chinese_chars
        )
        if never_split is None:
            self.never_split = []
        elif isinstance(never_split, (list, tuple)):
            tokens = []
            for item in never_split:
                tokens.append(_require_token("never_split entry", item))
            self.never_split = tokens
        else:
            raise WordPieceError("never_split must be a list of non-empty strings")
        self._never_split_re = self._compile_never_split(self.never_split)

    @staticmethod
    def _compile_never_split(never_split):
        if not never_split:
            return None
        # Longest-first so that overlapping entries match greedily.
        ordered = sorted(set(never_split), key=lambda item: (-len(item), item))
        pattern = "|".join(re.escape(item) for item in ordered)
        return re.compile(pattern)

    # -- public API ---------------------------------------------------
    def tokenize(self, text):
        """Return ``(tokens, offsets)`` for ``text``."""
        items = self.tokenize_with_spans(text)
        tokens = [token for token, _spans, _never in items]
        offsets = [
            [spans[0][0], spans[-1][1]] for _token, spans, _never in items
        ]
        return tokens, offsets

    def tokenize_with_spans(self, text):
        """Return ``[(token, char_spans, is_never_split)]``.

        ``char_spans`` holds one ``[index, index + 1)`` span in the raw text
        per character of the normalized ``token`` (expansion from lowercasing
        maps the produced characters back to the same source index).
        """
        _require_text("text", text)
        items = []
        pos = 0
        matches = self._never_split_re.finditer(text) if self._never_split_re else ()
        for match in matches:
            if match.start() > pos:
                items.extend(self._split_segment(text, pos, match.start()))
            token = match.group(0)
            start = match.start()
            spans = [[start + i, start + i + 1] for i in range(len(token))]
            items.append((token, spans, True))
            pos = match.end()
        if pos < len(text):
            items.extend(self._split_segment(text, pos, len(text)))
        return items

    # -- internals ----------------------------------------------------
    def _split_segment(self, text, start, end):
        """Clean ``text[start:end]`` and split it into normalized tokens."""
        units = self._clean_units(text, start, end)
        items = []
        for word in self._split_whitespace(units):
            for token_units in self._word_to_token_units(word):
                token = "".join(char for char, _idx in token_units)
                if not token:
                    continue
                spans = [[idx, idx + 1] for _char, idx in token_units]
                items.append((token, spans, False))
        return items

    def _clean_units(self, text, start, end):
        """Remove/discard control characters and mark whitespace positions."""
        units = []
        for idx in range(start, end):
            char = text[idx]
            if _is_discardable(char):
                continue
            if _is_whitespace(char):
                units.append((" ", idx))
            else:
                units.append((char, idx))
        return units

    @staticmethod
    def _split_whitespace(units):
        words = []
        current = []
        for char, idx in units:
            if char == " ":
                if current:
                    words.append(current)
                    current = []
            else:
                current.append((char, idx))
        if current:
            words.append(current)
        return words

    def _word_to_token_units(self, word):
        """Apply CJK isolation, case/accent folding and punctuation splitting."""
        token_units = []
        for chunk in self._split_chinese_units(word):
            normalized = self._normalize_units(chunk)
            token_units.extend(self._split_punctuation_units(normalized))
        return token_units

    def _split_chinese_units(self, word):
        if not self.tokenize_chinese_chars:
            return [word] if word else []
        chunks = []
        current = []
        for unit in word:
            if _is_chinese_char(ord(unit[0])):
                if current:
                    chunks.append(current)
                    current = []
                chunks.append([unit])
            else:
                current.append(unit)
        if current:
            chunks.append(current)
        return chunks

    def _normalize_units(self, units):
        """Lowercase, then NFD-normalize and drop ``Mn`` marks if requested."""
        if not units:
            return []
        if self.do_lower_case:
            raw = "".join(char for char, _idx in units)
            lowered = raw.lower()
            if len(lowered) == len(raw):
                # Lowercasing preserved character boundaries (the common case).
                mapping = [idx for _char, idx in units]
            else:
                # Lowercasing can be context sensitive (e.g. Greek final sigma)
                # and can expand one character into several; walk prefixes.
                mapping = []
                prev_len = 0
                for pos, unit in enumerate(units):
                    cur_len = len(raw[: pos + 1].lower())
                    if cur_len >= prev_len:
                        mapping.extend([unit[1]] * (cur_len - prev_len))
                    else:  # pragma: no cover - defensive for shrinking prefixes
                        del mapping[cur_len:]
                    prev_len = cur_len
                if len(mapping) < len(lowered):
                    mapping.extend([units[-1][1]] * (len(lowered) - len(mapping)))
            pieces = list(zip(lowered, mapping))
        else:
            pieces = list(units)

        normalized = []
        for char, idx in pieces:
            if self.strip_accents:
                for decomposed in unicodedata.normalize("NFD", char):
                    if unicodedata.category(decomposed) == "Mn":
                        continue
                    normalized.append((decomposed, idx))
            else:
                normalized.append((char, idx))
        return normalized

    @staticmethod
    def _split_punctuation_units(units):
        chunks = []
        current = []
        for unit in units:
            if _is_punctuation(unit[0]):
                if current:
                    chunks.append(current)
                    current = []
                chunks.append([unit])
            else:
                current.append(unit)
        if current:
            chunks.append(current)
        return chunks


class WordPieceTokenizer:
    """Greedy longest-match-first WordPiece encoder."""

    def __init__(
        self,
        vocab,
        unk_token="[UNK]",
        max_input_chars_per_word=100,
        subword_prefix="##",
    ):
        self.vocab = vocab if isinstance(vocab, dict) else dict(vocab)
        self.unk_token = _require_token("unk_token", unk_token)
        if (
            isinstance(max_input_chars_per_word, bool)
            or not isinstance(max_input_chars_per_word, int)
            or max_input_chars_per_word <= 0
        ):
            raise WordPieceError("max_input_chars_per_word must be a positive integer")
        self.max_input_chars_per_word = max_input_chars_per_word
        if not isinstance(subword_prefix, str):
            raise WordPieceError("subword_prefix must be a string")
        self.subword_prefix = subword_prefix

    def tokenize_word_with_spans(self, word):
        """Return ``[(piece, start, end)]`` with char indices into ``word``.

        On failure to match the whole word, a single ``unk_token`` spanning the
        entire word is returned (partial matches are discarded).
        """
        _require_text("word", word)
        if not word:
            return []
        if len(word) > self.max_input_chars_per_word:
            return [(self.unk_token, 0, len(word))]
        pieces = []
        start = 0
        while start < len(word):
            end = len(word)
            current = None
            while start < end:
                candidate = word[start:end]
                if start > 0:
                    candidate = self.subword_prefix + candidate
                if candidate in self.vocab:
                    current = candidate
                    break
                end -= 1
            if current is None:
                return [(self.unk_token, 0, len(word))]
            pieces.append((current, start, end))
            start = end
        return pieces

    def tokenize_word(self, word):
        """Return the list of subword tokens for ``word``."""
        return [piece for piece, _start, _end in self.tokenize_word_with_spans(word)]


class BertTokenizer:
    """Full BERT tokenizer: cleaning, WordPiece, pair encoding and decoding."""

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
        self.vocab = self._validate_vocab(vocab)
        self.id_to_token = {token_id: token for token, token_id in self.vocab.items()}
        self.unk_token = _require_token("unk_token", unk_token)
        self.cls_token = _require_token("cls_token", cls_token)
        self.sep_token = _require_token("sep_token", sep_token)
        self.pad_token = _require_token("pad_token", pad_token)
        if self.unk_token not in self.vocab:
            raise WordPieceError("unk_token must be present in vocab")
        if not isinstance(subword_prefix, str):
            raise WordPieceError("subword_prefix must be a string")
        self.subword_prefix = subword_prefix
        if never_split is None:
            self.never_split = []
        elif isinstance(never_split, (list, tuple)):
            self.never_split = [
                _require_token("never_split entry", item) for item in never_split
            ]
        else:
            raise WordPieceError("never_split must be a list of non-empty strings")
        self.basic = BasicTokenizer(
            do_lower_case=do_lower_case,
            strip_accents=strip_accents,
            tokenize_chinese_chars=tokenize_chinese_chars,
            never_split=self.never_split,
        )
        self.wordpiece = WordPieceTokenizer(
            self.vocab,
            unk_token=self.unk_token,
            max_input_chars_per_word=max_input_chars_per_word,
            subword_prefix=self.subword_prefix,
        )

    @staticmethod
    def _validate_vocab(vocab):
        if not isinstance(vocab, dict) or not vocab:
            raise WordPieceError("vocab must be a non-empty object")
        seen_ids = set()
        for token, token_id in vocab.items():
            if not isinstance(token, str) or not token:
                raise WordPieceError("vocab keys must be non-empty strings")
            if isinstance(token_id, bool) or not isinstance(token_id, int):
                raise WordPieceError("vocab ids must be integers")
            if token_id < 0:
                raise WordPieceError("vocab ids must be non-negative")
            if token_id in seen_ids:
                raise WordPieceError("vocab ids must be unique")
            seen_ids.add(token_id)
        if seen_ids != set(range(len(vocab))):
            raise WordPieceError(
                "vocab ids must form a contiguous range 0..len(vocab)-1"
            )
        return dict(vocab)

    # -- tokenization -------------------------------------------------
    def basic_tokenize(self, text):
        return self.basic.tokenize(text)

    def tokenize(self, text):
        """Return ``(tokens, ids, offsets, unk_count)``."""
        items = self.basic.tokenize_with_spans(text)
        tokens, ids, offsets = [], [], []
        unk_count = 0
        for token, char_spans, is_never_split in items:
            if is_never_split:
                if token in self.vocab:
                    pieces = [(token, 0, len(token))]
                else:
                    pieces = [(self.unk_token, 0, len(token))]
            else:
                pieces = self.wordpiece.tokenize_word_with_spans(token)
            for piece, char_start, char_end in pieces:
                tokens.append(piece)
                ids.append(self.vocab.get(piece, self.vocab[self.unk_token]))
                offsets.append(
                    [char_spans[char_start][0], char_spans[char_end - 1][1]]
                )
                if piece == self.unk_token:
                    unk_count += 1
        return tokens, ids, offsets, unk_count

    # -- sequence-pair encoding --------------------------------------
    def encode_pair(
        self,
        text_a,
        text_b=None,
        max_length=None,
        truncation="longest_first",
        add_special_tokens=True,
        pad_to_max_length=False,
    ):
        _require_text("text_a", text_a)
        if text_b is not None:
            _require_text("text_b", text_b)
        if truncation not in ("longest_first", "only_first", "only_second"):
            raise WordPieceError(
                "truncation must be one of: longest_first, only_first, only_second"
            )
        _require_bool("add_special_tokens", add_special_tokens)
        _require_bool("pad_to_max_length", pad_to_max_length)
        if max_length is not None and (
            isinstance(max_length, bool)
            or not isinstance(max_length, int)
            or max_length < 0
        ):
            raise WordPieceError("max_length must be a non-negative integer")
        if pad_to_max_length and max_length is None:
            raise WordPieceError("pad_to_max_length requires max_length")
        if pad_to_max_length and self.pad_token not in self.vocab:
            raise WordPieceError("pad_token must be present in vocab to pad")
        if add_special_tokens:
            if self.cls_token not in self.vocab:
                raise WordPieceError("cls_token must be present in vocab")
            if self.sep_token not in self.vocab:
                raise WordPieceError("sep_token must be present in vocab")

        tokens_a, ids_a, offsets_a, _ = self.tokenize(text_a)
        seq_a = list(zip(tokens_a, ids_a, offsets_a))
        if text_b is None:
            seq_b = []
        else:
            tokens_b, ids_b, offsets_b, _ = self.tokenize(text_b)
            seq_b = list(zip(tokens_b, ids_b, offsets_b))

        num_special = 0
        if add_special_tokens:
            num_special = 3 if text_b is not None else 2

        num_truncated = 0
        if max_length is not None:
            if max_length < num_special:
                raise WordPieceError(
                    "max_length is too small to hold the required special tokens"
                )
            if truncation == "longest_first":
                while len(seq_a) + len(seq_b) + num_special > max_length:
                    if len(seq_b) > len(seq_a):
                        seq_b.pop()
                    else:
                        seq_a.pop()
                    num_truncated += 1
            elif truncation == "only_first":
                budget = max_length - num_special - len(seq_b)
                if budget < 0:
                    raise WordPieceError(
                        "cannot satisfy max_length by truncating only the first sequence"
                    )
                if len(seq_a) > budget:
                    num_truncated += len(seq_a) - budget
                    seq_a = seq_a[:budget]
            else:  # only_second
                budget = max_length - num_special - len(seq_a)
                if budget < 0:
                    raise WordPieceError(
                        "cannot satisfy max_length by truncating only the second sequence"
                    )
                if len(seq_b) > budget:
                    num_truncated += len(seq_b) - budget
                    seq_b = seq_b[:budget]

        tokens, ids, offsets = [], [], []
        token_type_ids, attention_mask = [], []

        def append(token, token_id, offset, type_id):
            tokens.append(token)
            ids.append(token_id)
            offsets.append(offset)
            token_type_ids.append(type_id)
            attention_mask.append(1)

        if add_special_tokens:
            append(self.cls_token, self.vocab[self.cls_token], [0, 0], 0)
        for token, token_id, offset in seq_a:
            append(token, token_id, offset, 0)
        if add_special_tokens:
            append(self.sep_token, self.vocab[self.sep_token], [0, 0], 0)
        if text_b is not None:
            for token, token_id, offset in seq_b:
                append(token, token_id, offset, 1)
            if add_special_tokens:
                append(self.sep_token, self.vocab[self.sep_token], [0, 0], 1)

        if pad_to_max_length:
            pad_id = self.vocab[self.pad_token]
            while len(tokens) < max_length:
                tokens.append(self.pad_token)
                ids.append(pad_id)
                offsets.append([0, 0])
                token_type_ids.append(0)
                attention_mask.append(0)

        return {
            "op": "encode_pair",
            "tokens": tokens,
            "ids": ids,
            "token_type_ids": token_type_ids,
            "attention_mask": attention_mask,
            "offsets": offsets,
            "num_truncated_tokens": num_truncated,
        }

    # -- decoding -----------------------------------------------------
    def decode(self, ids, skip_special_tokens=False):
        if not isinstance(ids, list):
            raise WordPieceError("ids must be a list of integers")
        _require_bool("skip_special_tokens", skip_special_tokens)
        skip = set()
        if skip_special_tokens:
            skip = {
                self.unk_token,
                self.cls_token,
                self.sep_token,
                self.pad_token,
            }
            skip.update(self.never_split)
        tokens = []
        for token_id in ids:
            if isinstance(token_id, bool) or not isinstance(token_id, int):
                raise WordPieceError("ids must be a list of integers")
            if token_id not in self.id_to_token:
                raise WordPieceError(f"unknown token id: {token_id}")
            token = self.id_to_token[token_id]
            if token in skip:
                continue
            tokens.append(token)
        text = " ".join(tokens)
        if self.subword_prefix:
            text = text.replace(" " + self.subword_prefix, "")
        return tokens, text


def _get_operation_text(op, key):
    if key not in op:
        raise WordPieceError(f"operation is missing {key!r}")
    return _require_text(key, op[key])


def evaluate_case(case, default_name="case"):
    """Validate and execute a JSON case; return a report dictionary."""
    name = default_name
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    try:
        if not isinstance(case, dict):
            raise WordPieceError("case must be an object")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise WordPieceError("case must contain an operations list")
        tokenizer = BertTokenizer(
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
        for op in operations:
            if not isinstance(op, dict):
                raise WordPieceError("operation must be an object")
            kind = op.get("op")
            if kind == "basic_tokenize":
                text = _get_operation_text(op, "text")
                basic_tokens, basic_offsets = tokenizer.basic_tokenize(text)
                results.append(
                    {
                        "op": "basic_tokenize",
                        "tokens": basic_tokens,
                        "offsets": basic_offsets,
                    }
                )
            elif kind == "tokenize":
                text = _get_operation_text(op, "text")
                tokens, ids, offsets, unk_count = tokenizer.tokenize(text)
                results.append(
                    {
                        "op": "tokenize",
                        "tokens": tokens,
                        "ids": ids,
                        "offsets": offsets,
                        "unk_count": unk_count,
                    }
                )
            elif kind == "encode_pair":
                results.append(
                    tokenizer.encode_pair(
                        text_a=_get_operation_text(op, "text_a"),
                        text_b=op.get("text_b", None),
                        max_length=op.get("max_length", None),
                        truncation=op.get("truncation", "longest_first"),
                        add_special_tokens=op.get("add_special_tokens", True),
                        pad_to_max_length=op.get("pad_to_max_length", False),
                    )
                )
            elif kind == "decode":
                if "ids" not in op:
                    raise WordPieceError("operation is missing 'ids'")
                decode_tokens, decode_text = tokenizer.decode(
                    op["ids"], op.get("skip_special_tokens", False)
                )
                results.append(
                    {"op": "decode", "tokens": decode_tokens, "text": decode_text}
                )
            else:
                raise WordPieceError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except WordPieceError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
