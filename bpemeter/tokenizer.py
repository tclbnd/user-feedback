"""OpenAI GPT-2 byte-level BPE tokenizer, decoder, and chat token budget meter.

The implementation follows the original GPT-2 byte-level BPE scheme:

* every byte (0..255) is mapped onto a visible Unicode code point, and the
  mapping is a true bijection so it can be reversed during decoding;
* text is split with the GPT-2 pre-tokenizer regex (or left untouched in raw
  mode);
* each pre-token is converted to byte symbols and merged repeatedly using the
  merge pair with the *smallest rank* (the iterative, minimum-rank merge used by
  the reference implementation);
* special/control tokens are matched longest-first and gated by an explicit
  allow-list, so a caller cannot inject a control token that was not permitted;
* the chat budget meter drops old context and truncates the final message only
  on a token boundary that also yields complete UTF-8.
"""

import codecs
import re

__all__ = ["BpeError", "ByteLevelBPE", "bytes_to_unicode", "evaluate_case"]


class BpeError(ValueError):
    """Raised on tokenizer, vocabulary, or budget errors."""


# GPT-2 pre-tokenization.  The contraction alternatives come first, then
# (optionally space-prefixed) ASCII words / numbers / punctuation, then
# whitespace (with trailing whitespace handled by the look-ahead branch).
_GPT2_SPLIT_RE = re.compile(
    r"'s|'t|'re|'ve|'m|'ll|'d| ?[A-Za-z]+| ?[0-9]+| ?[^\sA-Za-z0-9]+|\s+(?!\S)|\s+"
)


def bytes_to_unicode():
    """Return the GPT-2 byte -> visible-Unicode-character bijection.

    Printable ASCII bytes map to themselves; the remaining bytes map into the
    U+0100.. range so that every byte has a printable, single-character
    representation.  The mapping covers all 256 byte values and is reversible.
    """

    # Byte values that map to themselves (printable ASCII and the Latin-1
    # letters/punctuation range), exactly as in OpenAI's GPT-2 encoder.
    bs = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("¡"), ord("¬") + 1))
        + list(range(ord("®"), ord("ÿ") + 1))
    )
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {b: chr(c) for b, c in zip(bs, cs)}


def _require_non_negative_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BpeError(f"{label} must be a non-negative integer")
    return value


class ByteLevelBPE:
    """A byte-level BPE tokenizer with GPT-2 semantics and special-token gating."""

    def __init__(self, vocab, merges=None, special_tokens=None, split_mode="gpt2_ascii"):
        if not isinstance(vocab, dict) or not vocab:
            raise BpeError("vocab must be a non-empty object")

        self.byte_encoder = bytes_to_unicode()
        self.byte_decoder = {ch: b for b, ch in self.byte_encoder.items()}

        cleaned_vocab = {}
        used_ids = set()
        for symbol, token_id in vocab.items():
            if not isinstance(symbol, str):
                raise BpeError("vocab keys must be strings")
            if isinstance(token_id, bool) or not isinstance(token_id, int) or token_id < 0:
                raise BpeError(f"vocab id for {symbol!r} must be a non-negative integer")
            if token_id in used_ids:
                raise BpeError(f"duplicate vocab id: {token_id}")
            cleaned_vocab[symbol] = token_id
            used_ids.add(token_id)

        missing = [sym for sym in self.byte_encoder.values() if sym not in cleaned_vocab]
        if missing:
            raise BpeError(
                "vocab must cover all 256 GPT-2 byte symbols; "
                f"missing {len(missing)} symbol(s)"
            )

        if split_mode not in ("gpt2_ascii", "raw"):
            raise BpeError(f"unsupported split mode: {split_mode!r}")

        self.vocab = cleaned_vocab
        self.decoder = {token_id: symbol for symbol, token_id in cleaned_vocab.items()}
        self.split_mode = split_mode
        self.merges = self._parse_merges(merges)
        self.merge_ranks = {pair: rank for rank, pair in enumerate(self.merges)}

        self.special_tokens = self._parse_special_tokens(special_tokens, used_ids)
        self.special_by_id = {
            token_id: token for token, token_id in self.special_tokens.items()
        }
        # Longest-first matching; insertion order is a deterministic tie breaker
        # for equally long tokens.
        self._special_sorted = sorted(self.special_tokens, key=len, reverse=True)

    # ------------------------------------------------------------------ setup
    def _parse_merges(self, merges):
        if merges is None:
            return []
        if not isinstance(merges, (list, tuple)):
            raise BpeError("merges must be a list")

        parsed = []
        seen = set()
        for item in merges:
            if isinstance(item, str):
                parts = item.split(" ")
                if len(parts) != 2 or not parts[0] or not parts[1]:
                    raise BpeError(f"merge must be 'left right': {item!r}")
                left, right = parts
            elif isinstance(item, (list, tuple)):
                if len(item) != 2 or not all(isinstance(p, str) for p in item):
                    raise BpeError(f"merge must be [left, right]: {item!r}")
                left, right = item
            else:
                raise BpeError(f"invalid merge: {item!r}")

            if left not in self.vocab or right not in self.vocab:
                raise BpeError(
                    f"merge references an unknown symbol: {left!r} {right!r}"
                )
            product = left + right
            if product not in self.vocab:
                raise BpeError(f"merge product is missing from vocab: {product!r}")
            pair = (left, right)
            if pair in seen:
                raise BpeError(f"duplicate merge: {left!r} {right!r}")
            seen.add(pair)
            parsed.append(pair)
        return parsed

    @staticmethod
    def _parse_special_tokens(special_tokens, vocab_ids):
        if special_tokens is None:
            return {}
        if not isinstance(special_tokens, dict):
            raise BpeError("special_tokens must be an object")

        parsed = {}
        seen_ids = set()
        for token, token_id in special_tokens.items():
            if not isinstance(token, str) or not token:
                raise BpeError("special token names must be non-empty strings")
            if isinstance(token_id, bool) or not isinstance(token_id, int) or token_id < 0:
                raise BpeError(
                    f"special token id for {token!r} must be a non-negative integer"
                )
            if token_id in seen_ids:
                raise BpeError(f"duplicate special token id: {token_id}")
            if token_id in vocab_ids:
                raise BpeError(f"special token id {token_id} collides with a vocab id")
            parsed[token] = token_id
            seen_ids.add(token_id)
        return parsed

    # ----------------------------------------------------------------- encode
    def _resolve_allowed_special(self, allowed_special):
        if isinstance(allowed_special, str):
            if allowed_special == "none":
                return frozenset()
            if allowed_special == "all":
                return frozenset(self.special_tokens)
            raise BpeError(f"invalid allowed_special: {allowed_special!r}")
        if isinstance(allowed_special, (list, tuple, set, frozenset)):
            allowed = set()
            for token in allowed_special:
                if not isinstance(token, str):
                    raise BpeError("allowed_special entries must be strings")
                allowed.add(token)
            # Unknown names simply never match; they carry no injection risk.
            return frozenset(allowed)
        raise BpeError("allowed_special must be 'none', 'all', or a list of strings")

    def _bpe_merge(self, symbols):
        """Iteratively merge the adjacent pair with the smallest merge rank."""

        word = list(symbols)
        while len(word) > 1:
            best_rank = None
            best_pos = None
            for i in range(len(word) - 1):
                rank = self.merge_ranks.get((word[i], word[i + 1]))
                if rank is not None and (best_rank is None or rank < best_rank):
                    best_rank = rank
                    best_pos = i
            if best_pos is None:
                break

            first, second = word[best_pos], word[best_pos + 1]
            merged = []
            i = 0
            while i < len(word):
                if i + 1 < len(word) and word[i] == first and word[i + 1] == second:
                    merged.append(first + second)
                    i += 2
                else:
                    merged.append(word[i])
                    i += 1
            word = merged
        return word

    def _encode_segment(self, segment, ids, tokens):
        if not segment:
            return
        if self.split_mode == "raw":
            pieces = [segment]
        else:
            pieces = [m.group(0) for m in _GPT2_SPLIT_RE.finditer(segment)]

        for piece in pieces:
            try:
                raw = piece.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise BpeError(f"text is not valid UTF-8: {exc}") from exc
            symbols = [self.byte_encoder[b] for b in raw]
            for symbol in self._bpe_merge(symbols):
                if symbol not in self.vocab:
                    raise BpeError(f"unknown symbol: {symbol!r}")
                ids.append(self.vocab[symbol])
                tokens.append(symbol)

    def encode(self, text, allowed_special="none", disallowed_special="raise"):
        """Encode text into ``(ids, tokens)``.

        Registered special tokens are matched longest-first.  Only tokens that
        are present in ``allowed_special`` are emitted as control tokens;
        otherwise ``disallowed_special`` decides between raising an error and
        treating the matched text as ordinary text.
        """

        if not isinstance(text, str):
            raise BpeError("text must be a string")
        allowed = self._resolve_allowed_special(allowed_special)
        if disallowed_special not in ("raise", "text"):
            raise BpeError(f"invalid disallowed_special: {disallowed_special!r}")

        ids = []
        tokens = []
        pos = 0
        length = len(text)

        while pos < length:
            # Find the earliest occurrence of any registered special token.
            next_pos = length
            for special in self._special_sorted:
                found = text.find(special, pos)
                if found != -1 and found < next_pos:
                    next_pos = found

            if next_pos == length:
                self._encode_segment(text[pos:], ids, tokens)
                break

            if next_pos > pos:
                self._encode_segment(text[pos:next_pos], ids, tokens)
                pos = next_pos

            # Longest-first match at the current position.
            matched = None
            for special in self._special_sorted:
                if text.startswith(special, pos):
                    matched = special
                    break

            if matched is None:  # Defensive fallback; should not normally occur.
                self._encode_segment(text[pos], ids, tokens)
                pos += 1
                continue

            if matched in allowed:
                ids.append(self.special_tokens[matched])
                tokens.append(matched)
            elif disallowed_special == "raise":
                raise BpeError(f"disallowed special token: {matched}")
            else:
                self._encode_segment(matched, ids, tokens)
            pos += len(matched)

        return ids, tokens

    # ----------------------------------------------------------------- decode
    def decode(self, ids, errors="replace"):
        """Decode token ids, treating contiguous normal-token bytes as UTF-8."""

        if errors not in ("replace", "strict"):
            raise BpeError(f"invalid decode error mode: {errors!r}")
        if not isinstance(ids, (list, tuple)):
            raise BpeError("ids must be a list of integers")

        pieces = []
        pending = bytearray()

        def flush():
            if pending:
                try:
                    pieces.append(bytes(pending).decode("utf-8", errors))
                except UnicodeDecodeError as exc:
                    raise BpeError(f"invalid UTF-8 byte sequence: {exc}") from exc
                pending.clear()

        for token_id in ids:
            if isinstance(token_id, bool) or not isinstance(token_id, int):
                raise BpeError(f"invalid token id: {token_id!r}")
            if token_id in self.special_by_id:
                flush()
                pieces.append(self.special_by_id[token_id])
            elif token_id in self.decoder:
                symbol = self.decoder[token_id]
                for ch in symbol:
                    byte = self.byte_decoder.get(ch)
                    if byte is None:
                        raise BpeError(
                            f"token id {token_id} contains non-byte-level "
                            f"character {ch!r}"
                        )
                    pending.append(byte)
            else:
                raise BpeError(f"unknown token id: {token_id}")

        flush()
        text = "".join(pieces)
        try:
            byte_count = len(text.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise BpeError(f"decoded text is not valid UTF-8: {exc}") from exc
        return text, byte_count

    # ------------------------------------------------------------ chat budget
    def _message_parts(self, message, tokens_per_message, tokens_per_name,
                       allowed_special, disallowed_special):
        role_ids, _ = self.encode(
            message["role"], allowed_special, disallowed_special
        )
        content_ids, _ = self.encode(
            message["content"], allowed_special, disallowed_special
        )
        name_ids = []
        if message["has_name"]:
            name_ids, _ = self.encode(
                message["name"], allowed_special, disallowed_special
            )
        overhead = (
            tokens_per_message
            + len(role_ids)
            + (tokens_per_name + len(name_ids) if message["has_name"] else 0)
        )
        return overhead, content_ids

    def chat_budget(self, op):
        """Drop old context, then trim the last message to the token budget."""

        if not isinstance(op, dict):
            raise BpeError("chat_budget operation must be an object")

        messages = op.get("messages")
        if not isinstance(messages, list):
            raise BpeError("messages must be a list")

        normalized = []
        for i, message in enumerate(messages):
            if not isinstance(message, dict):
                raise BpeError(f"message {i} must be an object")
            role = message.get("role")
            content = message.get("content")
            if not isinstance(role, str):
                raise BpeError(f"message {i} role must be a string")
            if not isinstance(content, str):
                raise BpeError(f"message {i} content must be a string")
            has_name = "name" in message
            name = message.get("name")
            if has_name and not isinstance(name, str):
                raise BpeError(f"message {i} name must be a string")
            normalized.append({
                "role": role,
                "content": content,
                "name": name,
                "has_name": has_name,
            })

        max_tokens = _require_non_negative_int(op.get("max_tokens"), "max_tokens")
        tokens_per_message = _require_non_negative_int(
            op.get("tokens_per_message", 3), "tokens_per_message"
        )
        tokens_per_name = _require_non_negative_int(
            op.get("tokens_per_name", 1), "tokens_per_name"
        )
        reply_primer = _require_non_negative_int(
            op.get("reply_primer", 3), "reply_primer"
        )
        preserve_system = op.get("preserve_system", True)
        if not isinstance(preserve_system, bool):
            raise BpeError("preserve_system must be a boolean")

        allowed_special = op.get("allowed_special", "none")
        disallowed_special = op.get("disallowed_special", "text")
        # Validate the options even when no message needs encoding.
        self._resolve_allowed_special(allowed_special)
        if disallowed_special not in ("raise", "text"):
            raise BpeError(f"invalid disallowed_special: {disallowed_special!r}")

        content_ids = []
        costs = []
        for message in normalized:
            overhead, c_ids = self._message_parts(
                message, tokens_per_message, tokens_per_name,
                allowed_special, disallowed_special,
            )
            content_ids.append(c_ids)
            costs.append(overhead + len(c_ids))

        kept = list(range(len(normalized)))
        dropped = []
        total_tokens = sum(costs) + reply_primer

        # Drop the oldest non-last messages first.  The final message is always
        # kept (it is only eligible for content truncation), and system
        # messages are protected when preserve_system is true.
        while total_tokens > max_tokens:
            candidate = None
            for position, index in enumerate(kept):
                if position == len(kept) - 1:
                    continue
                if preserve_system and normalized[index]["role"] == "system":
                    continue
                candidate = position
                break
            if candidate is None:
                break
            index = kept.pop(candidate)
            dropped.append(index)
            total_tokens -= costs[index]

        truncated = False
        last_content = normalized[kept[-1]]["content"] if kept else ""

        if total_tokens > max_tokens:
            if not kept:
                raise BpeError(
                    "fixed overhead exceeds max_tokens: "
                    f"{total_tokens} > {max_tokens}"
                )

            last_index = kept[-1]
            # Everything except the variable-size last-message content.
            fixed = total_tokens - len(content_ids[last_index])
            available = max_tokens - fixed
            if available < 0:
                raise BpeError(
                    f"fixed overhead exceeds max_tokens: {fixed} > {max_tokens}"
                )

            ids = content_ids[last_index]
            # A prefix is usable only if it ends on a token boundary *and* the
            # underlying byte stream is complete UTF-8 (no torn character).  An
            # incremental decoder makes this check linear in the token count:
            # a boundary is safe exactly when the decoder holds no buffered
            # partial character.
            decoder = codecs.getincrementaldecoder("utf-8")("strict")
            best = 0
            best_text = ""
            decoded = ""
            for count, token_id in enumerate(ids, start=1):
                if count > available:
                    break
                if token_id in self.special_by_id:
                    # A control token flushes the byte buffer during decoding;
                    # if a partial character is still buffered, strict decode
                    # would fail, and no longer prefix can repair it.
                    if decoder.getstate()[0]:
                        break
                    decoded += self.special_by_id[token_id]
                    best = count
                    best_text = decoded
                else:
                    symbol = self.decoder[token_id]
                    raw = bytearray()
                    for ch in symbol:
                        byte = self.byte_decoder.get(ch)
                        if byte is None:
                            raise BpeError(
                                f"token id {token_id} contains non-byte-level "
                                f"character {ch!r}"
                            )
                        raw.append(byte)
                    try:
                        decoded += decoder.decode(bytes(raw), final=False)
                    except UnicodeDecodeError as exc:
                        raise BpeError(
                            f"invalid UTF-8 byte sequence: {exc}"
                        ) from exc
                    complete = not decoder.getstate()[0]
                    if complete:
                        best = count
                        best_text = decoded

            if best < len(ids):
                truncated = True
                last_content = best_text
                removed = len(ids) - best
                costs[last_index] -= removed
                total_tokens -= removed

        return {
            "op": "chat_budget",
            "total_tokens": total_tokens,
            "kept_count": len(kept),
            "dropped_indices": dropped,
            "truncated": truncated,
            "last_content": last_content,
            "messages_tokens": [costs[index] for index in kept],
        }


def evaluate_case(case, default_name="case"):
    """Evaluate a fixture case and return the documented report dictionary."""

    name = (
        case.get("name")
        if isinstance(case, dict) and isinstance(case.get("name"), str)
        else default_name
    )
    try:
        if not isinstance(case, dict):
            raise BpeError("case must be an object")

        tok = ByteLevelBPE(
            case.get("vocab"),
            case.get("merges"),
            case.get("special_tokens"),
            case.get("split_mode", "gpt2_ascii"),
        )

        operations = case.get("operations", [])
        if not isinstance(operations, list):
            raise BpeError("operations must be a list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise BpeError("operation must be an object")
            kind = op.get("op")

            if kind == "encode":
                text = op.get("text")
                if not isinstance(text, str):
                    raise BpeError("encode text must be a string")
                ids, tokens = tok.encode(
                    text,
                    op.get("allowed_special", "none"),
                    op.get("disallowed_special", "raise"),
                )
                results.append({
                    "op": "encode",
                    "ids": ids,
                    "tokens": tokens,
                    "token_count": len(ids),
                    "byte_count": len(text.encode("utf-8")),
                })
            elif kind == "decode":
                ids = op.get("ids")
                if not isinstance(ids, list):
                    raise BpeError("decode ids must be a list")
                text, byte_count = tok.decode(ids, op.get("errors", "replace"))
                results.append({
                    "op": "decode",
                    "text": text,
                    "byte_count": byte_count,
                })
            elif kind == "chat_budget":
                results.append(tok.chat_budget(op))
            elif kind == "byte_map_check":
                raw = op.get("bytes")
                if not isinstance(raw, list):
                    raise BpeError("byte_map_check bytes must be a list")
                mapped = {}
                for byte in raw:
                    if (
                        isinstance(byte, bool)
                        or not isinstance(byte, int)
                        or not 0 <= byte <= 255
                    ):
                        raise BpeError(f"invalid byte value: {byte!r}")
                    mapped[str(byte)] = tok.byte_encoder[byte]
                results.append({
                    "op": "byte_map_check",
                    "mapped": mapped,
                    "bijection_size": len(tok.byte_encoder),
                })
            else:
                raise BpeError(f"unsupported op: {kind!r}")

        return {"name": name, "valid": True, "error": None, "results": results}
    except (BpeError, KeyError, TypeError) as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
