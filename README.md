# bpemeter

Zero-dependency Python 3.9 OpenAI GPT-2 Byte-Level BPE tokenizer, decoder, and chat token budget meter.

## Layout

- `bpemeter/__init__.py`, `bpemeter/tokenizer.py`: Exports `bytes_to_unicode`, `ByteLevelBPE`, `BpeError`, `evaluate_case`.
- `bpe_count.py`: CLI; `fixtures/`: JSON cases; `tests/test_bpemeter.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B bpe_count.py fixtures/basic_ascii.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

Case object fields:
- `name` (optional, stem default), `vocab` (`{symbol: id}` covering all 256 GPT-2 byte symbols, unique non-negative int IDs), `merges` (`["a b"]` or `[["a","b"]]` in rank order, symbols & products in `vocab`, no duplicates), `special_tokens` (optional `{token: id}` disjoint from `vocab`).
- `split_mode` (optional): `"gpt2_ascii"` (default: `'s/'t/'re/'ve/'m/'ll/'d`, optional leading space + `[A-Za-z]+`/`[0-9]+`/`[^\sA-Za-z0-9]+`, or `\s+(?!\S)|\s+`) or `"raw"`.
- `operations`:
  - `encode`: `{"op":"encode","text":str,"allowed_special":"none"|"all"|[str],"disallowed_special":"raise"|"text"}` (defaults `"none"`, `"raise"`). Longest-first specials; disallowed raise or encode as text.
  - `decode`: `{"op":"decode","ids":[int],"errors":"replace"|"strict"}` (default `"replace"`). Decodes contiguous normal-token bytes as UTF-8.
  - `chat_budget`: `{"op":"chat_budget","messages":[{"role","content","name"?}],"max_tokens":int,"tokens_per_message":3,"tokens_per_name":1,"reply_primer":3,"preserve_system":true,"allowed_special":"none","disallowed_special":"text"}`. Drops oldest non-last messages first (preserving `system` if true), then trims last `content` on a valid UTF-8 token boundary; fails if fixed overhead > `max_tokens`.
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
