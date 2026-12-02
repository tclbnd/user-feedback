# spmunigram

Zero-dependency Node.js (ESM) SentencePiece Unigram LM tokenizer (Google SentencePiece Unigram specification).

## Layout

- `src/unigram.mjs`: Exports `UnigramTokenizer`, `SpmError`, `evaluateCase`.
- `bin/spm-encode.mjs`: CLI; `fixtures/`: JSON cases; `tests/test_unigram.mjs`: `node:test` suite.

## CLI & Input JSON

```bash
node bin/spm-encode.mjs fixtures/basic_ascii.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

Case object fields:
- `name` (optional, defaults to file stem).
- `model`: `{"pieces": [{"id": int, "piece": str, "score": number, "type": "NORMAL"|"UNKNOWN"|"CONTROL"|"USER_DEFINED"|"BYTE"|"UNUSED"}], "options": {...}}`.
  - Unique non-negative int `id`, unique non-empty `piece`, finite numeric `score`, exactly one `UNKNOWN` piece; `BYTE` pieces match `^<0x[0-9A-F]{2}>$`; when `byte_fallback` is true, all 256 `<0x00>`..`<0xFF>` `BYTE` pieces are required; `UNUSED` pieces are skipped during encoding.
  - `options` defaults: `nfkc: true`, `add_dummy_prefix: true`, `remove_extra_whitespaces: true`, `byte_fallback: true`, `unk_surface: " ⁇ "`.
- `operations`:
  - `normalize`: `{"op": "normalize", "text": str}` -> normalizes plain spans (NFKC, whitespace handling, space -> `▁` U+2581, optional dummy prefix) while preserving `USER_DEFINED` symbols verbatim (longest-first).
  - `encode`: `{"op": "encode", "text": str, "add_bos": false, "add_eos": false}` -> Viterbi max-score segmentation (`unk` single-char score = `min(NORMAL scores) - 10.0`, `USER_DEFINED` score = `0`; ties favor earlier token start then smaller `id`). Unknown spans expand to `<0xXX>` when `byte_fallback` is true, or merge contiguous unknowns into one `<unk>` when false.
  - `decode`: `{"op": "decode", "ids": [int]}` -> skips `CONTROL`/`UNUSED`, renders `UNKNOWN` as `unk_surface`, keeps `USER_DEFINED` verbatim, reassembles contiguous `BYTE` tokens as UTF-8 (replacing invalid sequences with U+FFFD), strips one leading dummy `▁` when applicable, converts remaining `▁` to ASCII space.

## Output Contract

```json
[{
  "name": "basic_ascii", "valid": true, "error": null,
  "results": [
    {"op": "normalize", "normalized": "▁hi"},
    {"op": "encode", "ids": [3], "pieces": ["▁hi"], "viterbi_score": -1},
    {"op": "decode", "text": "hi"}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
