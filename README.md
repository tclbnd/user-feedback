# ldapfilter

Zero-dependency Python 3.9 LDAP search filter parser, ASN.1 BER codec, and three-valued directory evaluator following RFC 4515 and RFC 4511 (§4.5.1, §5.1).

## Layout

- `ldapfilter/__init__.py`, `ldapfilter/codec.py`: Exports `parse_filter`, `encode_ber`, `decode_ber`, `format_filter`, `evaluate_filter`, `evaluate_case`, `LdapFilterError`.
- `ldap_eval.py`: CLI; `fixtures/`: JSON cases; `tests/test_ldapfilter.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B ldap_eval.py fixtures/basic_eq.json [more_cases.json ...]
```

Each JSON object accepts optional `name` (default: stem), `filter` (RFC 4515) and/or `ber_hex` (BER hex), optional `schema`, and `entries` (`[{"dn": "...", "attrs": {"k": ["v", {"b64": "..."}]}}]`).
Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Evaluation Rules

- With `schema` (case-insensitive attr -> `{"syntax": "string"|"integer"|"octet", "case_exact": bool, "ordering": bool, "approx": bool}`), unknown attributes evaluate to `"UNDEFINED"`; without `schema`, attributes default to case-insensitive `string` (`ordering: true`, `approx: true`).
- Supported `extensibleMatch` rules: `caseIgnoreMatch` (`2.5.13.2`), `caseExactMatch` (`2.5.13.5`), `integerMatch` (`2.5.13.14`), `octetStringMatch` (`2.5.13.17`). Unknown or incompatible rules yield `"UNDEFINED"`.
- `approxMatch` equals `eq` unless `approx: true`, stripping ASCII non-alphanumerics and case-folding first.
- `:dn` additionally checks RDN pairs parsed from `dn`.
- `roundtrip_filter` formats the BER-decoded filter canonically: ASCII control bytes (`<0x20`, `0x7f`), `()*\`, and non-UTF-8 octets use lowercase `\xx` escapes; valid UTF-8 stays unescaped.

## Output Contract

```json
[{
  "name": "basic_eq", "valid": true, "error": null,
  "ber_hex": "a30e0402636e0408416c696365204c", "roundtrip_filter": "(cn=Alice L)",
  "evaluations": {"cn=Alice L,ou=Eng,dc=corp": "TRUE"}, "matched_dns": ["cn=Alice L,ou=Eng,dc=corp"]
}]
```

- `ber_hex`: canonical definite-length lowercase BER hex; `roundtrip_filter`: decoded back from `ber_hex`. If both `filter` and `ber_hex` are supplied, they must match.
- `evaluations`: maps each `dn` (input order) to `"TRUE"` / `"FALSE"` / `"UNDEFINED"`; `matched_dns`: `"TRUE"` DNs only.
- Invalid case: `valid: false`, non-empty `error`, `ber_hex: null`, `roundtrip_filter: null`, `evaluations: {}`, `matched_dns: []`.
