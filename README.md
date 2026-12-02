# c14nsaml

Zero-dependency Node.js (ESM) XML canonicalization and digest engine implementing **W3C Exclusive XML Canonicalization 1.0 (`Exc-C14N`, RFC 3741)** and **Canonical XML 1.0 (RFC 3076)** for SAML 2.0 assertion signing.

## Layout

- `src/c14n.mjs`: Exports `canonicalizeXml(xml, options)`, `evaluateCase(caseObj)`, and `C14nError`.
- `bin/c14n-xml.mjs`: CLI evaluating JSON canonicalization cases.
- `fixtures/`: Sample XML & SAML 2.0 assertion JSON cases.
- `tests/test_c14n.mjs`: `node:test` suite.

## Input JSON & CLI

```bash
node bin/c14n-xml.mjs fixtures/basic_doc.json [more_cases.json ...]
```

Each JSON file is an object:
- `name` (optional): defaults to filename without extension.
- `xml`: UTF-8 XML document string.
- `target_id` (optional): extract and canonicalize the unique element whose `ID`, `Id`, `id`, or `xml:id` attribute equals `target_id` (plus its subtree); when omitted or `null`, canonicalize the whole document.
- `inclusive_prefixes` (optional): array of prefixes or whitespace-delimited string for `InclusiveNamespaces PrefixList` (supports `#default`).
- `with_comments` (optional, default `false`): include XML comments (`#WithComments` mode).

Prints a JSON array to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

## Output Contract

```json
[{
  "name": "basic_doc",
  "valid": true,
  "error": null,
  "algorithm": "http://www.w3.org/2001/10/xml-exc-c14n#",
  "canonical_xml": "<doc a=\"1\" b=\"2\"><item></item></doc>",
  "sha256_b64": "3H8h9K...",
  "sha256_hex": "dc7f21...",
  "byte_length": 36
}]
```

- `algorithm`: `"http://www.w3.org/2001/10/xml-exc-c14n#WithComments"` when `with_comments` is `true`, otherwise `"http://www.w3.org/2001/10/xml-exc-c14n#"`.
- `sha256_b64` / `sha256_hex` / `byte_length`: SHA-256 digest (Base64 / lowercase hex) and UTF-8 byte length of `canonical_xml`.
- Malformed XML, unbound prefixes, duplicate attributes, relative namespace URIs, or missing/ambiguous `target_id` throw `C14nError` and produce `{ "name": "...", "valid": false, "error": "<message>" }`.
