# dnswire

Zero-dependency Python 3.9 RFC 1035 / RFC 2181 / RFC 4034 / RFC 6891 DNS wire-format packet parser, compression-pointer loop guard, and RRset canonical sorter.

## Layout

- `dnswire/__init__.py`, `dnswire/name.py`, `dnswire/packet.py`: Exports `DnsWireError`, `TYPE_NAMES`, `decode_name`, `canonicalize_name`, `canonical_name_wire`, `parse_packet`, `canonicalize_rrset`, `evaluate_case`.
- `dns_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_dns.json`, `strict_dnswire.json`); `tests/test_dnswire.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B dns_check.py fixtures/basic_dns.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `parse_packet`: `{"op": "parse_packet", "hex": str, "allow_forward_pointers"?: bool}` (default `false`).
  - `canonicalize_rrset`: `{"op": "canonicalize_rrset", "hex": str, "section"?: "answers" | "authorities" | "additionals", "allow_forward_pointers"?: bool}` (default `section: "answers"`, `allow_forward_pointers: false`).

Schema validation rules (violations return `valid: false` with exit code `1`):
- `case` must be an object with a `list` of `operations`; each `op` must be `"parse_packet"` or `"canonicalize_rrset"`.
- `hex` must be a `str` whose whitespace-stripped content is even-length ASCII hex (`[0-9A-Fa-f]*`).
- `allow_forward_pointers` (if provided) must be a `bool`.
- `section` (if provided) must be one of `"answers"`, `"authorities"`, `"additionals"`.

## DNS Wire & Canonicalization Rules Summary

- **12-byte header (RFC 1035 §4.1.1, RFC 2535, RFC 6891)**:
  - Packets shorter than 12 bytes return `ok: false, error_code: "truncated_header"`.
  - Unpack big-endian `id`, `flags`, `qdcount`, `ancount`, `nscount`, `arcount`.
  - Extract every flag bit: `qr=(f>>15)&1`, `opcode=(f>>11)&0xF`, `aa=(f>>10)&1`, `tc=(f>>9)&1`, `rd=(f>>8)&1`, `ra=(f>>7)&1`, `z=(f>>6)&1`, `ad=(f>>5)&1`, `cd=(f>>4)&1`, `rcode=f&0xF`.
  - `extended_rcode` equals `(opt.ext_rcode << 4) | rcode` when an EDNS0 `OPT` record is present in `additionals`, otherwise `rcode`.
  - Any leftover bytes after parsing all 4 sections return `ok: false, error_code: "trailing_bytes"`.
- **Domain name decoding & compression guard (RFC 1035 §2.3.4, §4.1.4)**:
  - Each label header byte `b`:
    - `0x00`: root terminator (root decodes to `"."`; non-root labels join with `"."` plus trailing `"."`, preserving original ASCII case).
    - `0x01..0x3F` (top 2 bits `00`): standard label of `1..63` bytes (must not exceed packet length, else `"truncated_name"`).
    - `0x40..0xBF` (top 2 bits `01` or `10`): reserved label types, reject with `"invalid_label_type"`.
    - `0xC0..0xFF` (top 2 bits `11`): 2-byte compression pointer `ptr = ((b & 0x3F) << 8) | next_byte` (missing second byte -> `"truncated_name"`).
  - Pointer safety:
    - `ptr >= len(packet)` -> `"pointer_out_of_bounds"`.
    - `ptr == pos` or `ptr` already in visited offsets -> `"pointer_loop"`.
    - When `allow_forward_pointers` is `false` and `ptr > pos` -> `"forward_pointer"`.
    - More than `32` pointer hops in a single name -> `"pointer_limit"`.
  - Expanded full wire length (including each 1-byte label length and final `0x00` root byte) must be `<= 255` bytes, else `"name_too_long"`.
- **Questions, RRs & RDATA (exact `rdlength` consumption)**:
  - Truncated Question/RR headers or `rdlength` past packet end -> `"truncated_section"`.
  - `TYPE_NAMES`: `1: A`, `2: NS`, `5: CNAME`, `6: SOA`, `12: PTR`, `15: MX`, `16: TXT`, `28: AAAA`, `33: SRV`, `41: OPT`; unknown types use `f"TYPE{rtype}"` with `{"raw_hex": rdata.hex()}`.
  - `A` (1): exact 4 bytes -> `{"address": "a.b.c.d"}`.
  - `AAAA` (28): exact 16 bytes -> `{"address": compressed_ipv6}`.
  - `NS` (2), `CNAME` (5), `PTR` (12): single compressed domain name decoded in full packet context consuming exact `rdlength` -> `{"target": name}`.
  - `MX` (15): uint16 `preference` + compressed `exchange` consuming exact `rdlength` -> `{"preference": int, "exchange": name}`.
  - `TXT` (16): `rdlength >= 1`, one or more length-delimited character-strings `[len_u8][bytes]` filling exact `rdlength` -> `{"strings": [...], "text": "".join(strings)}`.
  - `SRV` (33, RFC 2782): uint16 `priority`, `weight`, `port` + uncompressed `target` consuming exact `rdlength`; any compression pointer in `target` returns `"forbidden_compression"`.
  - `SOA` (6): compressed `mname` + compressed `rname` + 5 uint32 (`serial`, `refresh`, `retry`, `expire`, `minimum`) consuming exact `rdlength`.
  - `OPT` (41, RFC 6891): allowed only in `additionals`, at most once per packet, with root owner `"."`; `class` is `udp_payload_size`, `ttl` splits into `ext_rcode=(ttl>>24)&0xFF`, `edns_version=(ttl>>16)&0xFF`, `do=(ttl>>15)&1`, `z_flags=ttl&0x7FFF`; `rdata` is 0+ TLV options (`uint16 code`, `uint16 length`, `data`) filling exact `rdlength`. Any violation returns `"invalid_opt"`.
  - Any other RDATA size mismatch or extra trailing RDATA bytes -> `"invalid_rdata"`.
- **Canonical RRset ordering & deduplication (RFC 4034 §6, RFC 2181 §5.2)**:
  - `canonicalize_name(name)` lowercases ASCII `A-Z` to `a-z`; `canonical_name_wire(name)` encodes the uncompressed lowercase wire form.
  - Group non-`OPT` records in the target section by `(canonical_owner, class, type)`; set `min_ttl = min(ttl)`.
  - Build each record's uncompressed big-endian `canonical_rdata`: lowercase and decompress embedded domain names for `NS`, `CNAME`, `PTR`, `MX`, `SOA`, `SRV`; keep raw bytes unchanged for `A`, `AAAA`, `TXT`, and unknown types (never alter `TXT` case).
  - Sort records within each RRset by unsigned big-endian byte order of `canonical_rdata` (shorter matching head sorts first) and deduplicate identical `canonical_rdata`.
  - Sort RRsets by RFC 4034 §6.1 canonical DNS name order (comparing reversed lowercase label byte tuples right-to-left, e.g. `example.` < `a.example.` < `z.a.example.` < `b.example.`), then `(class, type)`.

## Output Contract

```json
[{
  "name": "basic_dns",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse_packet", "ok": true, "error_code": null,
      "header": {"id": 4660, "qr": 1, "opcode": 0, "aa": 1, "tc": 0, "rd": 1, "ra": 1, "z": 0, "ad": 0, "cd": 0, "rcode": 0, "extended_rcode": 0, "qdcount": 1, "ancount": 1, "nscount": 0, "arcount": 0},
      "questions": [{"qname": "example.com.", "qtype": 1, "qtype_name": "A", "qclass": 1}],
      "answers": [{"name": "example.com.", "type": 1, "type_name": "A", "class": 1, "ttl": 300, "rdlength": 4, "rdata": {"address": "93.184.216.34"}, "rdata_hex": "5db8d822"}],
      "authorities": [], "additionals": []
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
