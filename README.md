# smtpenv

Zero-dependency Python 3.9 RFC 5321 SMTP envelope path parser, session command state machine, ESMTP parameter validator, and DATA dot-unstuffing engine.

## Layout

- `smtpenv/__init__.py`, `smtpenv/paths.py`, `smtpenv/session.py`: Exports `SmtpSchemaError`, `parse_path`, `run_session`, `evaluate_case`.
- `smtp_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_smtp.json`, `strict_rfc5321.json`); `tests/test_smtpenv.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B smtp_check.py fixtures/basic_smtp.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse_path`: `{"op": "parse_path", "raw": str, "role": "mail_from" | "rcpt_to"}`. Validates a bracketed SMTP path and returns `{"op": "parse_path", "ok": bool, "normalized": str | null, "local_part": str | null, "domain": str | null, "error": str | null}`.
  - `session`: `{"op": "session", "lines": list[str], "config"?: {"max_message_bytes"?: int >= 1 (default 65536), "max_recipients"?: int >= 1 (default 100)}}`. Simulates an SMTP command/data stream line-by-line (each string represents one CRLF-delimited wire line without trailing `\r\n`).

Schema violations (non-dict case, non-list `operations`, unknown `op`, invalid `role`, non-string `raw`, non-list or non-str `lines`, non-dict `config`, `bool` or `< 1` integers in `config`) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 5321 Rules Summary

- **Envelope paths (`<...>`)**:
  - Must be enclosed in `<` and `>`.
  - `role == "mail_from"` accepts empty reverse path `<>` (`normalized: ""`, `local_part: ""`, `domain: ""`); `role == "rcpt_to"` rejects `<>`.
  - `role == "rcpt_to"` accepts domainless `<postmaster>` (case-insensitive, `normalized: "postmaster"`, `local_part: "postmaster"`, `domain: ""`).
  - Optional obsolete source route (`@hop1,@hop2:mailbox`) is validated (each hop must be a valid domain) and stripped before validating `mailbox`.
  - `local_part`: up to 64 UTF-8 bytes; either dot-atom (`atext` segments separated by single `.`, no leading/trailing/consecutive `.`) or quoted-string (`"..."` allowing printable ASCII `0x20..0x7E` with `\"`/`\\` escapes).
  - `domain`: lowercased standard DNS domain (labels `1..63` chars `[A-Za-z0-9-]`, no leading/trailing `-`, total length `<= 253`), or address literal `[a.b.c.d]` (strict IPv4, no leading zeros), or `[IPv6:<addr>]` (valid IPv6, normalized to canonical RFC 5952 lowercase inside `[IPv6:...]`).
  - Normalized mailbox keeps `local_part` case intact and lowercases `domain` (except `postmaster` normalized to `"postmaster"`).
- **Session state machine & reply codes**:
  - States: `INIT`, `GREETED`, `IN_MAIL`, `HAS_RCPT`, `DATA`, `CLOSED`.
  - `EHLO <domain|literal>` -> `250`, enables ESMTP, resets any active mail transaction, transitions to `GREETED` (invalid argument -> `501`).
  - `HELO <domain>` -> `250`, disables ESMTP, resets any active mail transaction, transitions to `GREETED` (invalid domain -> `501`).
  - `MAIL FROM:<path>[ params...]` -> valid only in `GREETED` (else `503`). Syntax/path/param syntax errors -> `501`; `SIZE` > `max_message_bytes` -> `552`; unknown ESMTP param -> `555`. ESMTP parameters are only accepted after `EHLO` (after `HELO`, any parameter yields `501`). Duplicate parameter keys yield `501`. Supported params (case-insensitive keys): `SIZE=<non-neg-int>` and `BODY=7BIT|8BITMIME` (case-insensitive value, stored uppercase). On success -> `250`, transitions to `IN_MAIL`.
  - `RCPT TO:<path>` -> valid only in `IN_MAIL` or `HAS_RCPT` (else `503`). Bad path -> `501`. Deduplicates recipients by `(local_part, domain.lower())` (case-insensitive for `postmaster`); adding a distinct recipient beyond `max_recipients` yields `452` without aborting the transaction. On success -> `250`, transitions to `HAS_RCPT`.
  - `DATA` (no arguments; extra args -> `501`) -> valid only in `HAS_RCPT` (else `503`). Emits `354` and enters `DATA` mode.
  - In `DATA` mode: a line equal to `"."` ends the message. Any other line starting with `"."` has its first `"."` removed (RFC 5321 §4.5.2 dot-unstuffing). Byte length sums `len(unstuffed_line.encode("utf-8")) + 2` (for `\r\n`) per content line. On terminating `"."`: if bytes `> max_message_bytes`, emits `552` and drops the transaction; else emits `250` and appends the accepted transaction `{"mail_from", "rcpt_to", "esmtp_params", "body", "bytes"}` (`body` joins unstuffed lines with `"\n"`). In both cases returns to `GREETED`. If input ends while still in `DATA` mode, sets `unterminated_data: true`.
  - `RSET` (no args, else `501`) -> `250`, clears active transaction; stays in `INIT` if not greeted else `GREETED`.
  - `NOOP` -> `250` in any non-`CLOSED` state.
  - `QUIT` -> `221`, transitions to `CLOSED`. Any command in `CLOSED` state -> `503`.
  - Unknown command in non-`CLOSED` state -> `500`.

## Output Contract

```json
[{
  "name": "basic_smtp",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "session",
      "final_state": "CLOSED",
      "esmtp": true,
      "unterminated_data": false,
      "replies": [{"line": "EHLO client.example.com", "code": 250}],
      "transactions": [
        {
          "mail_from": "alice@example.com",
          "rcpt_to": ["bob@example.com"],
          "esmtp_params": {},
          "body": "Hello",
          "bytes": 7
        }
      ]
    }
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
