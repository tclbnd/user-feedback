# wordpiecelib

Zero-dependency Python 3.9 BERT WordPiece tokenizer, Unicode text cleaner, character offset mapper, and sequence-pair encoder.

## Layout

- `wordpiecelib/__init__.py`, `wordpiecelib/tokenizer.py`: Exports `WordPieceError`, `BasicTokenizer`, `WordPieceTokenizer`, `BertTokenizer`, `evaluate_case`.
- `wp_tokenize.py`: CLI; `fixtures/`: JSON cases; `tests/test_wordpiece.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B wp_tokenize.py fixtures/basic_english.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

Case object fields:
- `name` (optional `str`, stem default).
- `vocab`: non-empty object `{token: id}` with non-empty string keys and unique non-negative integer IDs (booleans rejected) forming a strict contiguous range `0 .. len(vocab) - 1`; `unk_token` must be present.
- Tokenizer options (optional): `do_lower_case` (`true`), `strip_accents` (`null`, follows `do_lower_case` when `null`), `tokenize_chinese_chars` (`true`), `max_input_chars_per_word` (positive int, `100`), `subword_prefix` (`"##"`), `unk_token` (`"[UNK]"`), `cls_token` (`"[CLS]"`), `sep_token` (`"[SEP]"`), `pad_token` (`"[PAD]"`), `never_split` (`[]`, list of non-empty strings matched longest-first directly on raw text before normalization and kept intact without case/accent/punctuation/WordPiece splitting; maps to `unk_token` if absent from `vocab`).
- `BasicTokenizer` rules (Google BERT `tokenization.py`):
  - Clean text: remove `U+0000`, `U+FFFD`, and Unicode control categories `Cc`/`Cf`/`Cn`/`Co` except `\t`/`\n`/`\r`; treat `' '`, `\t`, `\n`, `\r`, and category `Zs` as whitespace separators.
  - CJK splitting (`tokenize_chinese_chars=true`): isolate characters in the 8 official BERT CJK ranges (`U+4E00-U+9FFF`, `U+3400-U+4DBF`, `U+20000-U+2A6DF`, `U+2A700-U+2B73F`, `U+2B740-U+2B81F`, `U+2B820-U+2CEAF`, `U+F900-U+FAFF`, `U+2F800-U+2FA1F`).
  - Case & accents (non-`never_split`): lowercase first when `do_lower_case=true`, then Unicode `NFD` normalize and strip `Mn` marks when effective `strip_accents=true`.
  - Punctuation splitting: isolate ASCII punctuation ranges (`33-47`, `58-64`, `91-96`, `123-126`) and Unicode `P*` characters. Drop tokens that become empty after cleaning/stripping.
- `WordPieceTokenizer` rules:
  - Non-`never_split` words with `len(word) > max_input_chars_per_word` emit a single `unk_token`.
  - Greedy longest-prefix match from `start=0` (`end` decreasing to `start`), prepending `subword_prefix` whenever `start > 0`. If any remaining substring fails to match `vocab`, discard partial matches and emit a single `unk_token` for the entire word.
- Character offsets (`offsets`):
  - Each surviving normalized character retains its original `[idx, idx + 1)` span in the raw input text. A token covering normalized indices `[a, b)` maps to `[spans[a][0], spans[b - 1][1]]`, and an entire-word `unk_token` fallback maps to `[spans[0][0], spans[-1][1]]`. `never_split` tokens keep their raw `[start, end)` span; inserted special/pad tokens in `encode_pair` use `[0, 0]`.
- `operations`:
  - `basic_tokenize`: `{"op": "basic_tokenize", "text": str}`.
  - `tokenize`: `{"op": "tokenize", "text": str}`.
  - `encode_pair`: `{"op": "encode_pair", "text_a": str, "text_b": str|null, "max_length": int|null, "truncation": "longest_first"|"only_first"|"only_second", "add_special_tokens": true, "pad_to_max_length": false}`. Builds `[CLS] A [SEP]` (when `text_b` is omitted/`null`) or `[CLS] A [SEP] B [SEP]` (when `text_b` is a `str`, including `""`), with `token_type_ids` (`0` through first `[SEP]`, `1` for `B` and second `[SEP]`) and `attention_mask` (`1` real, `0` pad). `longest_first` pops one token at a time from the longer side (breaking ties by popping `A`); `only_first`/`only_second` fail if budget cannot be met; `max_length` must fit required special tokens; `pad_to_max_length=true` requires `max_length` and `pad_token` in `vocab` (`token_type_ids=0`, `attention_mask=0`, `offsets=[0, 0]`). `cls_token`/`sep_token` must be in `vocab` when `add_special_tokens=true`.
  - `decode`: `{"op": "decode", "ids": [int], "skip_special_tokens": false}`. Validates integer IDs in `vocab`; if `skip_special_tokens=true`, removes `{unk_token, cls_token, sep_token, pad_token} | set(never_split)`; joins remaining tokens with `" "` and replaces `" " + subword_prefix` with `""`.

## Output Contract

```json
[{
  "name": "basic_english", "valid": true, "error": null,
  "results": [
    {"op": "basic_tokenize", "tokens": ["hello", "world"], "offsets": [[0, 5], [6, 11]]},
    {"op": "tokenize", "tokens": ["hello", "world"], "ids": [4, 5], "offsets": [[0, 5], [6, 11]], "unk_count": 0},
    {"op": "encode_pair", "tokens": ["[CLS]", "hello", "world", "[SEP]"], "ids": [2, 4, 5, 3], "token_type_ids": [0, 0, 0, 0], "attention_mask": [1, 1, 1, 1], "offsets": [[0, 0], [0, 5], [6, 11], [0, 0]], "num_truncated_tokens": 0},
    {"op": "decode", "tokens": ["hello", "world"], "text": "hello world"}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
