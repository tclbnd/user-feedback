# bpemeter

Zero-dependency Python 3.9 OpenAI GPT-2 Byte-Level BPE tokenizer, decoder, and chat token budget meter.

## Layout

- `bpemeter/__init__.py`, `bpemeter/tokenizer.py`: Exports `bytes_to_unicode`, `ByteLevelBPE`, `BpeError`, `evaluate_case`.
- `bpe_count.py`: CLI; `fixtures/`: JSON cases; `tests/test_bpemeter.py`: `unittest` suite.

## Tokenizer Semantics

- `bytes_to_unicode()` is the full GPT-2 bijection: printable ASCII maps to itself, other bytes map into `U+0100..`, covering all 256 bytes and reversing back to the same byte (e.g. `32 -> "Ġ"`, `127 -> "ġ"`, `255 -> "ÿ"`).
- Pre-tokenization uses the GPT-2 regex `'s|'t|'re|'ve|'m|'ll|'d| ?[A-Za-z]+| ?[0-9]+| ?[^\sA-Za-z0-9]+|\s+(?!\S)|\s+` (or treats the whole input as one segment with `split_mode: "raw"`).
- Each pre-token is converted to byte symbols and merged **iteratively by the adjacent pair with the smallest merge rank**, re-scanning after every merge (not leftmost-first, not single-pass).
- Special tokens are matched **longest-first**. `allowed_special` is `"none"`, `"all"`, or an explicit list; a matched token not in the allow-list is either rejected (`disallowed_special: "raise"`) or encoded as ordinary text (`"text"`). Only allow-listed tokens are ever emitted as control-token IDs.
- `decode` accumulates the bytes of contiguous normal tokens and decodes them as one UTF-8 stream, so multi-token characters (CJK, emoji) reassemble correctly; special tokens flush the byte buffer and are emitted verbatim.

## CLI & Input JSON

```bash
python3 -B bpe_count.py fixtures/basic_ascii.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

Case object fields:
- `name` (optional, stem default), `vocab` (`{symbol: id}` covering all 256 GPT-2 byte symbols, unique non-negative int IDs), `merges` (`["a b"]` or `[["a","b"]]` in rank order, symbols & products in `vocab`, no duplicates), `special_tokens` (optional `{token: id}` disjoint from `vocab` and the byte symbols).
- `split_mode` (optional): `"gpt2_ascii"` (default) or `"raw"`.
- `operations`:
  - `encode`: `{"op":"encode","text":str,"allowed_special":"none"|"all"|[str],"disallowed_special":"raise"|"text"}` (defaults `"none"`, `"raise"`). Longest-first specials; disallowed raise or encode as text.
  - `decode`: `{"op":"decode","ids":[int],"errors":"replace"|"strict"}` (default `"replace"`). Decodes contiguous normal-token bytes as UTF-8; `strict` rejects torn sequences.
  - `chat_budget`: `{"op":"chat_budget","messages":[{"role","content","name"?}],"max_tokens":int,"tokens_per_message":3,"tokens_per_name":1,"reply_primer":3,"preserve_system":true,"allowed_special":"none","disallowed_special":"text"}`. Total = `tokens_per_message + role + content + (tokens_per_name + name if present)` per message, plus `reply_primer`. Drops oldest non-last messages first (preserving `system` if true), then trims the last `content` on a token boundary that is also complete UTF-8; fails if fixed overhead > `max_tokens`. `messages_tokens` lists the per-message cost of the kept messages (after truncation).
  - `byte_map_check`: `{"op":"byte_map_check","bytes":[int]}`.

## Output Contract

```json
[{
  "name": "basic_ascii", "valid": true, "error": null,
  "results": [
    {"op": "encode", "ids": [256], "tokens": ["hi"], "token_count": 1, "byte_count": 2},
    {"op": "decode", "text": "hi", "byte_count": 2},
    {"op": "chat_budget", "total_tokens": 8, "kept_count": 1, "dropped_indices": [], "truncated": false, "last_content": "hi", "messages_tokens": [5]},
    {"op": "byte_map_check", "mapped": {"32": "Ġ"}, "bijection_size": 256}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
