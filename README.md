# qparse

Zero-dependency Python 3.9 boolean query parser, semantic validator, and in-memory document retrieval engine for enterprise knowledge search.

## Layout

- `qparse/__init__.py`, `qparse/parser.py`, `qparse/engine.py`: Exports `QuerySchemaError`, `QuerySyntaxError`, `tokenize_text`, `tokenize_query`, `parse_query`, `format_ast`, `evaluate_query`, `evaluate_case`.
- `qparse_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_queries.json`, `strict_queries.json`); `tests/test_qparse.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B qparse_check.py fixtures/basic_queries.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any case has an invalid schema or read error, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `schema` (optional `dict`):
  - `allowed_fields` (non-empty `list[str]`, default `["title", "body", "tag", "author", "date"]`): valid field names matching `[A-Za-z_][A-Za-z0-9_]*`, unique case-insensitively.
  - `date_fields` (`list[str]`, default `["date"]` if `"date"` is allowed else `[]`): subset of `allowed_fields`.
  - `default_fields` (non-empty `list[str]`, default non-date subset of `["title", "body"]` or all non-date allowed fields): subset of `allowed_fields` excluding `date_fields`, searched when a query term has no explicit field qualifier.
  - `max_depth` (`int >= 1`, no `bool`, default `8`): maximum parenthesis nesting depth.
  - `max_terms` (`int >= 1`, no `bool`, default `32`): maximum leaf term count.
  - `all_negative_policy` (`"reject"` | `"match_all_minus"`, default `"reject"`).
- `documents` (optional `list[dict]`, default `[]`): each document must have a unique non-empty string `id`; other fields must be `str` or `list[str]`; any present date field must be a single valid `YYYY-MM-DD` string.
- `operations` (non-empty `list[dict]`):
  - `{"op": "parse", "query": str, "schema"?: dict}`: parses and validates `query` (optional per-operation `schema` merges over case `schema`).
  - `{"op": "search", "query": str, "schema"?: dict}`: parses, validates, and evaluates `query` against `documents`, returning matching document IDs in original document order.

Schema errors (invalid case structure, duplicate document IDs, invalid document date values, invalid schema types/bounds, unknown `op`, non-string `query`) return `valid: false` with exit code `1`. Query-level syntax or validation errors return `valid: true` at the case level with `ok: false`, a structured `error_code`, and `error` message on that operation.

## Query Grammar, Validation & Evaluation Rules

1. **Lexical rules**:
   - Whitespace separates tokens. Parentheses `(` and `)` group sub-expressions.
   - Boolean operators are **uppercase only**: `AND`, `OR`, `NOT`. Lowercase words such as `and`, `or`, `not` are ordinary search terms.
   - Exact phrases use double quotes `"..."` (no embedded newlines). Unclosed quotes fail with `unclosed_quote`; empty phrases (`""`, `"   "`, or punctuation-only phrases yielding zero tokens) fail with `empty_phrase`.
   - Unary negation `-` must attach directly (no intervening whitespace) to a term, phrase, field expression, or `(` (e.g., `-spam`, `-"low quality"`, `-tag:draft`, `-(a OR b)`). Standalone `-`, `- term`, trailing `-`, `--term`, or `-)` fail with `invalid_negation`. Hyphens inside words (e.g., `gpt-4`) stay part of the single word.
   - Field qualifiers use `field:value` with `field` matching `[A-Za-z_][A-Za-z0-9_]*` (case-insensitive, normalized to lowercase). Missing field name, missing value, whitespace directly after `:`, or grouping `field:(...)` fail with `invalid_field_syntax`. Fields outside `allowed_fields` fail with `unknown_field`.
   - Date ranges apply only to `date_fields` (otherwise `range_not_allowed`): `[START TO END]`, `{START TO END}`, `[START TO END}`, or `{START TO END}` where `TO` must be uppercase (`invalid_range` on malformed syntax, missing bracket, or `[* TO *]`). Each bound is either `*` (unbounded) or a real calendar date `YYYY-MM-DD` (`invalid_date` for bad format or non-existent dates like `2025-02-29`). When both bounds are concrete dates, `START > END` fails with `reversed_date_range`, and `START == END` with either bracket open (`{` or `}`) fails with `empty_date_range`. Date fields also accept exact `date:YYYY-MM-DD` (`invalid_date` if invalid), and reject wildcards (`wildcard_not_allowed`).
   - Wildcards: only single trailing `*` with at least one preceding alphanumeric character is allowed (e.g., `llm*`, `gpt-4*`). Bare `*`, leading `*foo`, interior `f*o`, or multiple `*` fail with `invalid_wildcard`. Inside double quotes, `*` is treated literally as punctuation, not a wildcard.

2. **Precedence, implicit `AND`, and syntax checks**:
   - Empty or whitespace-only query fails with `empty_query`.
   - Precedence from highest to lowest: unary `NOT` / `-` (right-associative) > `AND` (left-associative) > `OR` (left-associative).
   - **Implicit `AND`**: whenever a complete primary/group (`term`, `phrase`, `field:...`, `)`) is immediately followed by another expression starter (`term`, `phrase`, `field:...`, `(`, `NOT`, `-`), an implicit `AND` is inserted with the exact same precedence as explicit `AND` (e.g., `a OR b c` parses as `(a OR (b AND c))`; `a (b OR c)` parses as `(a AND (b OR c))`; `"x y" -z` parses as `("x y" AND (NOT z))`).
   - Empty parentheses `()` fail with `empty_group`; unmatched `(` or `)` fail with `unbalanced_parens`; leading/trailing or consecutive binary operators (`AND a`, `a OR`, `a AND OR b`) fail with `invalid_operator`; `NOT` without a valid operand (`a NOT`, `NOT )`, `NOT OR a`) fails with `invalid_negation`.

3. **Safety limits & pure-negative policy**:
   - `depth` is the maximum parenthesis nesting depth (`0` if no parentheses, `1` for `(a)`, `2` for `((a))`). `depth > max_depth` fails with `max_depth_exceeded`.
   - `term_count` is the number of leaf predicates in the AST. `term_count > max_terms` fails with `max_terms_exceeded`.
   - `all_negative` detects unbounded negative queries recursively: leaf -> `false`; `NOT(c)` -> `not all_negative(c)`; `AND(l, r)` -> `all_negative(l) and all_negative(r)`; `OR(l, r)` -> `all_negative(l) or all_negative(r)`. If `all_negative` is `true` and `all_negative_policy == "reject"`, fail with `all_negative_query`; if `"match_all_minus"`, evaluate against all documents.

4. **Canonical query formatting & in-memory evaluation**:
   - Canonical strings fully parenthesize operators: `(NOT X)`, `(L AND R)`, `(L OR R)`. Leaves format as lowercase `term`, `stem*`, `"w1 w2"`, `field:val`, or `field:[START TO END]` (preserving exact open/closed brackets and normalized spacing).
   - Text tokenization (`tokenize_text`) extracts lowercase tokens matching `[a-z0-9]+(?:-[a-z0-9]+)*|[\u4e00-\u9fff]`. List-valued document fields evaluate each element independently (phrases never match across list items or across fields).
   - Word leaves require exact token equality; trailing wildcard `stem*` matches any token starting with `stem`; phrases require contiguous token-sequence equality; date bounds compare calendar order honoring inclusive `[]` vs exclusive `{}`. Unqualified leaves match if any field in `default_fields` matches.

## Output Contract

```json
[{
  "name": "basic_queries",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "search",
      "ok": true,
      "error_code": null,
      "error": null,
      "canonical": "(title:rag AND body:vector)",
      "depth": 0,
      "term_count": 2,
      "all_negative": false,
      "matched_ids": ["d1"],
      "match_count": 1
    }
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
