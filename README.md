# chattpl

Zero-dependency Node.js (ESM) sandboxed Jinja2 Chat Template engine (HuggingFace Transformers & Jinja2 core subset).

## Layout

- `src/engine.mjs`: Exports `renderChatTemplate(template, context, options)` and `TemplateError`.
- `bin/render-chat.mjs`: CLI; `fixtures/`: JSON cases; `tests/test_chattpl.mjs`: `node:test` suite.

## CLI

```bash
node bin/render-chat.mjs <case.json> [case2.json ...]
```

Each JSON file has `{ "name"?, "template", "context"?, "options"? }`. Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Contract

`renderChatTemplate(template, context = {}, options = {})` implements the HuggingFace `chat_template` / Jinja2 subset:

- **Whitespace**: `{%-`/`{{-`/`{#-` strip all preceding static whitespace; `-%}`/`-}}`/`-#}` strip all following static whitespace (static text only, never dynamic output). `options.trim_blocks` (default `false`) strips one newline after `{% %}`/`{# #}` (overridden by `+%}`); `options.lstrip_blocks` (default `false`) strips leading line spaces/tabs before `{% %}`/`{# #}` (overridden by `{%+`). Trailing newlines are preserved unless stripped.
- **Scopes & `namespace()`**: `{% set %}` inside `{% for %}` is loop-scoped (`{% if %}` shares outer scope). `namespace(k=v)` allows cross-loop `{% set ns.k = ... %}` updates (non-namespace attribute `set` throws `TemplateError`).
- **Expressions**: `for` (`else`, tuple unpacking, `loop.index`/`index0`/`revindex`/`revindex0`/`first`/`last`/`length`), Python truthiness (`[]`, `{}`, `""`, `0`, `false`, `none`, undefined falsy), short-circuit `and`/`or`/`not` (returning operands), `in`/`not in`, `is [not] defined|none|string|mapping|sequence`, inline conditional `a if cond else b`, `~`, arithmetic (`+ - * / // % **`, Python modulo/floor-division semantics), negative indexing/slicing `s[a:b:c]`, stringification (`undefined`->`""`, `null`->`"None"`, `true`->`"True"`, `false`->`"False"`), plus the `namespace()` and `range()` builtins.
- **Filters**: `trim`, `lower`, `upper`, `capitalize`, `length`, `join`, `default` (`d`, `boolean=true`), `tojson` (compact standard JSON, no HTML escaping, optional `indent`/`sort_keys`), plus `string`, `list`, `first`, `last`, `replace`. Filter chains (`a | trim | lower`) and keyword arguments are supported.
- **Sandbox**: Block `__proto__`, `constructor`, `prototype`, and `_`-prefixed attributes (own properties only); enforce `maxDepth` (default `32`) and `maxSteps` (default `10000`). Errors throw `TemplateError`.

Valid report:

```json
{ "file": "fixtures/basic_chat.json", "name": "basic_chat", "valid": true, "rendered": "...", "char_count": 12, "sha256_prefix": "0123456789abcdef" }
```

- Invalid report: `{ "file": "...", "name": "...", "valid": false, "error": "<message>" }`.
