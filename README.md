# grammarfsm

Zero-dependency Node.js (ESM) `llama.cpp` GBNF grammar parser and forward UTF-8 byte-mask state machine (`ggml-org/llama.cpp` GBNF specification).

## Layout

- `src/gbnf.mjs`: Exports `compileGrammar(source, startRule)`, `evaluateCase(caseObj)`, and `GrammarError`.
- `bin/gbnf-mask.mjs`: CLI evaluating JSON grammar/prefix cases.
- `fixtures/`: Sample JSON cases; `tests/test_gbnf.mjs`: `node:test` suite.

## CLI

```bash
node bin/gbnf-mask.mjs <case.json> [case2.json ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all cases have valid grammars, `1` if any fails, `2` if no args.

## Input & Output Contract

Each JSON file is an object with `grammar` (GBNF text), optional `name` (defaults to stem), optional `start_rule` (defaults to `"root"`), and `queries` (array of `{"prefix": "<utf8>"}` or `{"prefix_hex": "<hex bytes>"}`).

`compileGrammar` parses standard GBNF (`::=`, `|`, `(...)`, `*`, `+`, `?`, `{m}`, `{m,}`, `{m,n}`, `"..."`, `[...]`, `[^...]`, `.`, `#` comments, standard & `\x`/`\u`/`\U` escapes) and throws `GrammarError` on syntax errors, undefined/duplicate rules, missing start rule, or direct/indirect left recursion / nullable repetition loops.

Valid report:

```json
{
  "file": "fixtures/basic_literal.json",
  "name": "basic_literal",
  "valid": true,
  "error": null,
  "rule_count": 1,
  "results": [
    {
      "prefix_hex": "6f",
      "prefix_valid": true,
      "can_end": false,
      "in_partial_utf8": false,
      "allowed_byte_count": 2,
      "allowed_bytes": [107, 112],
      "allowed_ascii": "kp"
    }
  ]
}
```

- `prefix_hex`: lowercase hex of the queried prefix bytes.
- `prefix_valid`: whether the prefix matches a valid UTF-8 prefix accepted by the grammar.
- `can_end`: whether EOS is allowed immediately after the prefix (always `false` mid-UTF-8).
- `in_partial_utf8`: `true` when `prefix_valid` is `true` and ends in an incomplete multi-byte UTF-8 sequence.
- `allowed_bytes`: sorted unique byte values (`0..255`) valid as the next UTF-8 byte; `allowed_ascii`: printable ASCII (`0x20..0x7E`) subset in ascending order.
- Invalid grammar/input report: `valid: false`, non-empty `error`, `rule_count: 0`, `results: []`.
