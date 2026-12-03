# mailhdr

Zero-dependency Python 3.9 RFC 5322 / RFC 2047 email header unfolding, encoded-word decoding, and mailbox/group address routing engine.

## Layout

- `mailhdr/__init__.py`, `mailhdr/headers.py`, `mailhdr/address.py`: Exports `MailHeaderError`, `unfold_headers`, `decode_encoded_words`, `parse_addresses`, `route_message`, `evaluate_case`.
- `mailhdr_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_mailhdr.json`, `strict_mailhdr.json`); `tests/test_mailhdr.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B mailhdr_check.py fixtures/basic_mailhdr.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have `valid: true`, `1` if any case fails schema/read validation, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `unfold`: `{"op": "unfold", "raw"?: str, "raw_b64"?: str}` (provide exactly one of `raw` or `raw_b64`).
  - `decode_words`: `{"op": "decode_words", "text": str, "strict_words"?: bool}` (default `strict_words: false`).
  - `parse_addresses`: `{"op": "parse_addresses", "value": str}`.
  - `route`: `{"op": "route", "raw"?: str, "raw_b64"?: str, "routes": [{"target": str, "domain"?: str, "group"?: str}], "default_target"?: str}` (default `"default"`).

Invalid outer schemas (bad JSON, missing/empty `operations`, unknown `op`, both/neither `raw` and `raw_b64`, invalid base64, wrong field types, non-bool `strict_words`) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`. Protocol-level parse failures within a valid operation return `ok: false` inside that operation's result object.

## RFC 5322 & RFC 2047 Rules

- **Header Unfolding (RFC 5322 §2.2.3)**:
  - Line breaks must be strict CRLF (`\r\n`); bare `\n` or bare `\r` anywhere in the header block is rejected (`ok: false`). Only US-ASCII printable characters (`0x20..0x7E`), `HTAB` (`0x09`), and `CRLF` are allowed.
  - Processing stops at the first empty line (`\r\n\r\n`).
  - Unfolding removes only the `CRLF` immediately preceding `SP` (`0x20`) or `HTAB` (`0x09`) and preserves that `WSP` and all subsequent whitespace intact (no whitespace collapsing and no `\t` to space conversion). A continuation line before any header field is rejected.
  - Each logical header line must contain `:`; the field name before `:` must be non-empty `ftext` (ASCII `0x21..0x7E`, excluding `:`). Leading and trailing `SP`/`HTAB` around the unfolded field body are stripped.
- **Encoded-Words (RFC 2047 §2, §4, §5, §6)**:
  - Syntax: `=?charset?encoding?encoded-text?=` separated from surrounding plain text by linear whitespace (`SP`/`HTAB`). Embedded fragments such as `foo=?utf-8?Q?bar?=` or concatenated `=?utf-8?Q?a?==?utf-8?Q?b?=` without LWS are invalid.
  - `charset` (case-insensitive) supports `utf-8`, `us-ascii`, `iso-8859-1`, `latin-1`, and `gb18030`. `encoding` (case-insensitive) supports `B`/`b` and `Q`/`q`.
  - `encoded-text` must be non-empty printable ASCII (`0x21..0x7E`) containing no spaces, controls, or `?`.
  - `Q` encoding decodes `_` to ASCII space (`0x20`) and `=XX` (two hex digits `0-9A-Fa-f`) to the corresponding byte; lone `=` or non-hex escapes are invalid.
  - `B` encoding requires strict Base64 (`[A-Za-z0-9+/]+={0,2}`, length divisible by 4, canonical zero padding bits).
  - Pure LWS (`SP`/`HTAB`) between two adjacent successfully decoded encoded-words is discarded; whitespace between an encoded-word and a plain word (or an invalid word) is preserved verbatim.
  - Adjacent valid encoded-words sharing the same normalized charset have their decoded byte streams concatenated before strict charset decoding, enabling multi-byte UTF-8 characters split across adjacent encoded-words to decode losslessly. If combined decoding fails, individual words are decoded where possible and undecodable words are treated as invalid.
  - Invalid encoded-words contract: when `strict_words` is `false`, invalid encoded-words are kept verbatim in `text` and recorded in `invalid_words` (in order), and surrounding whitespace is preserved; when `strict_words` is `true`, any invalid encoded-word yields `ok: false`.
- **Nested Comments, Quoted Strings & Addresses (RFC 5322 §3.2.2, §3.2.4, §3.4)**:
  - Comments `(...)` outside quoted strings may nest arbitrarily and support backslash escapes (`\(`, `\)`, `\\`); comments are stripped as whitespace separators (they never merge adjacent atoms). Unclosed `(` or unmatched `)` is rejected.
  - Quoted strings `"..."` support `\"` and `\\` escapes; parentheses, commas, colons, semicolons, spaces, and `@` inside quotes are literal data, never delimiters or comments. Unclosed quotes are rejected. Per RFC 2047 §5, encoded-words inside quoted strings or `addr-spec` are never decoded.
  - `addr-spec` (`local-part@domain`): `local-part` is either a valid `dot-atom` (no leading/trailing `.` or `..`) or a non-empty `quoted-string`; `domain` is a valid dot-separated hostname (labels 1–63 ASCII alnum/hyphen, no leading/trailing hyphen, normalized to lowercase) or `[domain-literal]`. `address` preserves the quoted literal when quoted (e.g. `"a, b"@example.com`), while `local_part` holds the unescaped logical local part.
  - `angle-addr` (`[display-name] <addr-spec>`): `display-name` decodes RFC 2047 encoded-words in unquoted atoms (discarding LWS between adjacent encoded-words) while keeping quoted segments literal, joining phrases with a single space. Unclosed `<`, extra `>`, nested `<`, empty `<>`, or trailing tokens after `>` are rejected.
  - Groups (`display-name : [mailbox-list] ;`): group names decode RFC 2047 phrases. Members expand into `mailboxes` with `group` set to the group name and are summarized in `groups`. Empty groups (e.g. `undisclosed:;` or `empty: (none);`) are valid (`addresses: []`, no mailbox entries). Nested groups, unclosed groups missing `;`, stray `;` outside groups, and empty comma elements are rejected.
- **Routing (`route`)**:
  - Unfolds headers, decodes `Subject` (default `""`, using `decode_encoded_words(subject, strict_words=False)`), parses all `To` and `Cc` headers in order, deduplicates recipients by normalized `address` (first occurrence wins), and matches each recipient against `routes` in order (a rule matches when its specified `domain` equals recipient's lowercase domain and its specified `group` equals recipient's group; omitted fields match any), falling back to `default_target`.

## Output Contract

- `unfold`: `{"op": "unfold", "ok": true, "headers": [{"name": "Subject", "value": "..."}], "error": null}`
- `decode_words`: `{"op": "decode_words", "ok": true, "text": "...", "invalid_words": [], "error": null}`
- `parse_addresses`: `{"op": "parse_addresses", "ok": true, "mailboxes": [{"display_name": "...", "address": "...", "local_part": "...", "domain": "...", "group": null}], "groups": [{"name": "...", "addresses": [...]}], "error": null}`
- `route`: `{"op": "route", "ok": true, "subject": "...", "recipients": [{"display_name": "...", "address": "...", "local_part": "...", "domain": "...", "group": null, "target": "..."}], "groups": [...], "targets": {"ops-q": ["a@x.com"]}, "error": null}`
