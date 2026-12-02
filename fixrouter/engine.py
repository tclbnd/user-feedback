"""FIX 4.4 TagValue parser and session processor.

Implements, per the FIX 4.4 specification:

* byte-exact framing: BeginString(8), BodyLength(9) and CheckSum(10) are
  verified byte-by-byte instead of trusting the declared values;
* length-prefixed binary payloads (e.g. RawDataLength(95)/RawData(96)) are
  read by byte count, so embedded SOH delimiters or ``10=`` lookalikes
  inside the payload cannot corrupt the field stream;
* repeating groups (and nested sub-groups) are unpacked into structured
  entries keyed by their counter tag instead of overwriting each other in
  a flat dictionary;
* the session layer applies the inbound MsgSeqNum(34) state machine:
  accept / resend_request on a gap / ignore_dup for PossDup retransmits /
  disconnect on a too-low sequence number without PossDupFlag.
"""
import base64

SOH = 0x01
BEGIN_STRING = b"FIX.4.4"


class FixError(ValueError):
    """Raised when a FIX 4.4 frame cannot be parsed."""


# FIX 4.4 length/data field pairs: a length tag is immediately followed by
# its data tag whose value occupies exactly <length> raw bytes (and may
# itself contain SOH or "tag=" byte patterns).
LENGTH_TO_DATA = {
    "93": "89",    # SignatureLength / Signature
    "95": "96",    # RawDataLength / RawData
    "212": "213",  # XmlDataLen / XmlData
    "348": "349",  # EncodedIssuerLen / EncodedIssuer
    "350": "351",  # EncodedSecurityDescLen / EncodedSecurityDesc
    "352": "353",  # EncodedListStatusTextLen / EncodedListStatusText
    "354": "355",  # EncodedTextLen / EncodedText
    "356": "357",  # EncodedSubjectLen / EncodedSubject
    "358": "359",  # EncodedHeadlineLen / EncodedHeadline
    "360": "361",  # EncodedAllocTextLen / EncodedAllocText
    "362": "363",  # EncodedListExecInstLen / EncodedListExecInst
    "364": "365",  # EncodedSettlInstTextLen / EncodedSettlInstText
    "618": "619",  # EncodedLegIssuerLen / EncodedLegIssuer
    "622": "623",  # EncodedLegSecurityDescLen / EncodedLegSecurityDesc
}
DATA_TAGS = frozenset(LENGTH_TO_DATA.values())


def _group(first, members, nested=None):
    return {"first": first, "members": frozenset(members), "nested": nested or {}}


# Repeating-group dictionary (subset of the FIX 4.4 data dictionary that
# covers order, market-data and party workflows).  Each entry records the
# delimiter (first) tag, the scalar member tags and nested sub-groups.
_PTY_SUB = _group("523", {"523", "803"})                       # NoPartySubIDs(802)
_NPTY_SUB = _group("545", {"545", "807"})                      # NoNestedPartySubIDs(806)
_PARTIES = _group("448", {"448", "447", "452"}, {"802": _PTY_SUB})          # NoPartyIDs(453)
_NESTED_PARTIES = _group("524", {"524", "525", "538"}, {"806": _NPTY_SUB})  # NoNestedPartyIDs(539)
_SEC_ALT_ID = _group("455", {"455", "456"})                    # NoSecurityAltID(454)
_LEG_SEC_ALT_ID = _group("605", {"605", "606"})                # NoLegSecurityAltID(604)
_UNDL_SEC_ALT_ID = _group("763", {"763", "764"})               # NoUnderlyingSecurityAltID(762)

GROUPS = {
    "33": _group("58", {"58", "354", "355"}),                  # NoLinesOfText
    "73": _group("11", {                                       # NoOrders
        "11", "67", "526", "54", "38", "152", "40", "44", "99",
        "15", "117", "60", "58", "354", "355", "1", "660",
    }, {"453": _PARTIES}),
    "78": _group("79", {"79", "661", "736", "467", "80"},      # NoAllocs
                 {"539": _NESTED_PARTIES}),
    "136": _group("137", {"137", "138", "139", "891"}),        # NoMiscFees
    "199": _group("104", {"104"}),                             # NoIOIQualifiers
    "215": _group("216", {"216", "217"}),                      # NoRoutingIDs
    "232": _group("233", {"233", "234"}),                      # NoStipulations
    "267": _group("269", {"269"}),                             # NoMDEntryTypes
    "268": _group("269", {                                     # NoMDEntries
        "269", "270", "271", "272", "273", "274", "275", "276", "277",
        "278", "279", "280", "281", "282", "283", "284", "286", "287",
        "288", "289", "290", "291", "292", "293", "294", "295", "299",
        "346", "387", "388", "451", "813", "828", "1020", "1023",
        "40", "15", "117", "58", "354", "355",
    }),
    "382": _group("375", {"375", "337", "438", "655"}),        # NoContraBrokers
    "386": _group("336", {"336", "625"}),                      # NoTradingSessions
    "453": _PARTIES,                                           # NoPartyIDs
    "454": _SEC_ALT_ID,                                        # NoSecurityAltID
    "539": _NESTED_PARTIES,                                    # NoNestedPartyIDs
    "552": _group("54", {                                      # NoSides
        "54", "41", "11", "526", "67", "583", "586", "1", "204",
        "660", "581", "589", "590", "591",
    }, {"453": _PARTIES}),
    "555": _group("600", {                                     # NoLegs
        "600", "601", "602", "603", "607", "608", "609", "764", "610",
        "611", "248", "249", "250", "251", "252", "253", "257", "599",
        "596", "597", "598", "254", "612", "942", "613", "614", "615",
        "616", "617", "618", "619", "620", "621", "622", "623", "624",
        "556", "740", "739", "955", "956", "564", "565", "690",
    }, {"604": _LEG_SEC_ALT_ID, "683": _group("688", {"688", "689"})}),
    "711": _group("311", {                                     # NoUnderlyings
        "311", "312", "309", "305", "462", "463", "310", "763", "313",
        "542", "315", "241", "242", "243", "244", "245", "246", "256",
        "595", "592", "593", "594", "247", "316", "941", "317", "436",
        "435", "308", "306", "362", "363", "307", "364", "365", "877",
        "878", "318", "879", "810", "882", "883", "884", "885", "886",
    }, {"762": _UNDL_SEC_ALT_ID,
        "887": _group("888", {"888", "889"})}),                # NoUnderlyingStips
    "862": _group("528", {"528", "529", "863"}),               # NoCapacities
    "864": _group("865", {"865", "866", "1145", "867", "868"}),  # NoEvents
    "870": _group("871", {"871", "872"}),                      # NoInstrAttrib
}


def _read_tag(raw, pos, end):
    eq = raw.find(b"=", pos, end)
    if eq < 0:
        raise FixError("malformed field: missing '='")
    tag_b = raw[pos:eq]
    if not tag_b or not tag_b.isdigit():
        raise FixError(f"malformed tag: {tag_b!r}")
    return tag_b.decode("ascii"), eq


def _split_pairs(raw, start, end):
    """Split the message body into ordered (tag, value, is_binary) triples.

    Length-prefixed data fields are consumed by byte count so embedded
    delimiters inside binary payloads are preserved verbatim.
    """
    pairs = []
    pos = start
    pending_data_tag = None
    pending_len = 0
    while pos < end:
        tag, eq = _read_tag(raw, pos, end)
        if pending_data_tag is not None:
            if tag != pending_data_tag:
                raise FixError(
                    f"length tag expects data tag {pending_data_tag}, found {tag}")
            vstart = eq + 1
            vend = vstart + pending_len
            if vend >= end or raw[vend] != SOH:
                raise FixError(f"data field {tag} overruns its declared length")
            pairs.append((tag, raw[vstart:vend], True))
            pos = vend + 1
            pending_data_tag = None
            continue
        soh = raw.find(b"\x01", eq + 1, end + 1)
        if soh < 0 or soh > end:
            raise FixError(f"unterminated field {tag}")
        value = raw[eq + 1:soh]
        pairs.append((tag, value, False))
        pos = soh + 1
        if tag in LENGTH_TO_DATA:
            if not value.isdigit():
                raise FixError(f"invalid data length for tag {tag}: {value!r}")
            pending_len = int(value)
            if pending_len < 0:
                raise FixError(f"negative data length for tag {tag}")
            pending_data_tag = LENGTH_TO_DATA[tag]
    if pending_data_tag is not None:
        raise FixError(f"length tag not followed by data tag {pending_data_tag}")
    return pairs


def _decode_scalar(tag, value):
    try:
        return value.decode("ascii")
    except UnicodeDecodeError:
        raise FixError(f"non-ASCII bytes in scalar field {tag}") from None


def _parse_group_entries(pairs, i, gdef, count_tag):
    entries = []
    first = gdef["first"]
    while i < len(pairs):
        tag, value, is_bin = pairs[i]
        if tag != first:
            break
        entry = {}
        entry[tag] = value.hex() if is_bin else value
        i += 1
        while i < len(pairs):
            tag, value, is_bin = pairs[i]
            if tag == first:
                break  # next entry of this group
            if tag in gdef["nested"]:
                sub_count = _group_count(tag, value)
                sub_entries, i = _parse_group_entries(
                    pairs, i + 1, gdef["nested"][tag], tag)
                if len(sub_entries) != sub_count:
                    raise FixError(
                        f"group {tag} declares {sub_count} entries, "
                        f"parsed {len(sub_entries)}")
                entry[tag] = sub_entries
                continue
            if tag not in gdef["members"]:
                break  # tag does not belong to this group: entry is complete
            if tag in entry:
                raise FixError(f"duplicate tag {tag} inside group {count_tag}")
            entry[tag] = value.hex() if is_bin else value
            i += 1
        entries.append(entry)
    return entries, i


def _group_count(tag, value):
    if not value.isdigit():
        raise FixError(f"group count tag {tag} is not a non-negative integer")
    return int(value)


def _build_fields(pairs):
    """Build the top-level scalar field map and repeating-group map."""
    fields = {}
    groups = {}
    i = 0
    while i < len(pairs):
        tag, value, is_bin = pairs[i]
        if tag in GROUPS and not is_bin:
            count = _group_count(tag, value)
            entries, i = _parse_group_entries(pairs, i + 1, GROUPS[tag], tag)
            if len(entries) != count:
                raise FixError(
                    f"group {tag} declares {count} entries, parsed {len(entries)}")
            groups[tag] = entries
            continue
        if tag in fields:
            raise FixError(f"duplicate tag {tag}")
        fields[tag] = value.hex() if is_bin else value
        i += 1
    return fields, groups


def parse_message(raw: bytes) -> dict:
    if not raw:
        raise FixError("empty message")
    if not isinstance(raw, (bytes, bytearray)):
        raise FixError("message must be bytes")
    raw = bytes(raw)

    # --- Standard header: BeginString(8) then BodyLength(9) ---------------
    if not raw.startswith(b"8="):
        raise FixError("missing BeginString(8)")
    soh = raw.find(b"\x01")
    if soh < 0:
        raise FixError("unterminated BeginString(8)")
    begin = raw[2:soh]
    if begin != BEGIN_STRING:
        raise FixError(f"unsupported BeginString: {begin!r}")
    pos = soh + 1
    if raw[pos:pos + 2] != b"9=":
        raise FixError("BodyLength(9) must follow BeginString(8)")
    soh = raw.find(b"\x01", pos)
    if soh < 0:
        raise FixError("unterminated BodyLength(9)")
    len_b = raw[pos + 2:soh]
    if not len_b.isdigit():
        raise FixError(f"invalid BodyLength: {len_b!r}")
    body_start = soh + 1
    body_end = body_start + int(len_b)

    # --- Standard trailer: CheckSum(10) must be the final 7 bytes ---------
    trailer = raw[body_end:]
    if len(trailer) != 7 or not trailer.startswith(b"10=") \
            or not trailer[3:6].isdigit() or trailer[6] != SOH:
        raise FixError(
            "BodyLength mismatch or malformed CheckSum(10) trailer")
    declared_ck = int(trailer[3:6])
    computed_ck = sum(raw[:body_end]) % 256
    if declared_ck != computed_ck:
        raise FixError(
            f"CheckSum mismatch: declared {declared_ck:03d}, "
            f"computed {computed_ck:03d}")

    # --- Body fields ------------------------------------------------------
    pairs = _split_pairs(raw, body_start, body_end)
    decoded = []
    for tag, value, is_bin in pairs:
        decoded.append((tag, value if is_bin else _decode_scalar(tag, value), is_bin))
    decoded.insert(0, ("9", str(int(len_b)), False))
    decoded.insert(0, ("8", begin.decode("ascii"), False))
    decoded.append(("10", f"{declared_ck:03d}", False))
    fields, groups = _build_fields(decoded)

    for required in ("35", "34", "49", "56", "52"):
        if required not in fields:
            raise FixError(f"missing required header tag {required}")
    seq_b = fields["34"]
    if not seq_b.isdigit():
        raise FixError(f"invalid MsgSeqNum(34): {seq_b!r}")
    seq_num = int(seq_b)
    if seq_num < 1:
        raise FixError("MsgSeqNum(34) must be a positive integer")

    return {
        "fields": fields,
        "groups": groups,
        "msg_type": fields["35"],
        "seq_num":seq_num,
        "poss_dup": fields.get("43") == "Y",
    }


def _check_poss_dup_timestamps(fields):
    """A PossDupFlag(43)=Y retransmit must carry a sane OrigSendingTime(122)."""
    if fields.get("43") != "Y":
        return
    orig = fields.get("122")
    if orig is None:
        raise FixError("PossDupFlag(43)=Y but OrigSendingTime(122) is missing")
    sending = fields.get("52")
    if sending is not None and orig > sending:
        raise FixError(
            "OrigSendingTime(122) is later than SendingTime(52): "
            "retransmit timestamp anomaly")


def inspect_session(spec: dict, fallback_name: str = "session") -> dict:
    name = spec.get("name") or fallback_name
    expected_seq = int(spec.get("initial_expected_seq", 1))
    if expected_seq < 1:
        raise FixError("initial_expected_seq must be a positive integer")
    msgs = spec.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise FixError("session must contain non-empty messages list")
    results = []
    disconnected = False
    for i, item in enumerate(msgs):
        mid = item.get("id") or f"m{i + 1}"
        result = {
            "id": mid,
            "valid": False,
            "action": None,
            "msg_type": None,
            "seq_num": None,
            "resend_range": None,
            "fields": {},
            "groups": {},
            "error": None,
        }
        results.append(result)

        if disconnected:
            result["action"] = "disconnected"
            result["error"] = "session disconnected; inbound message dropped"
            continue

        try:
            raw = bytes.fromhex(item["raw_hex"]) if "raw_hex" in item \
                else base64.b64decode(item["raw_b64"])
            parsed = parse_message(raw)
            _check_poss_dup_timestamps(parsed["fields"])
        except Exception as exc:
            result["action"] = "reject"
            result["error"] = str(exc)
            continue

        result["msg_type"] = parsed["msg_type"]
        result["seq_num"] = parsed["seq_num"]
        result["fields"] = parsed["fields"]
        result["groups"] = parsed["groups"]
        seq = parsed["seq_num"]

        if seq == expected_seq:
            fields = parsed["fields"]
            if parsed["msg_type"] == "4" and fields.get("123") == "Y" \
                    and "36" in fields:
                # SequenceReset-GapFill: jump the expected sequence forward.
                new_seq = fields["36"]
                if not new_seq.isdigit() or int(new_seq) <= seq:
                    result["action"] = "reject"
                    result["error"] = (
                        f"invalid NewSeqNo(36)={new_seq!r} on gap fill")
                    continue
                expected_seq = int(new_seq)
            else:
                expected_seq = seq + 1
            result["valid"] = True
            result["action"] = "accept"
        elif seq > expected_seq:
            # Sequence gap: queue the message and ask for retransmission of
            # the missing range; expected sequence does not advance.
            result["valid"] = True
            result["action"] = "resend_request"
            result["resend_range"] = [expected_seq, seq - 1]
        elif parsed["poss_dup"]:
            # Late retransmit of an already-processed sequence number.
            result["valid"] = True
            result["action"] = "ignore_dup"
        else:
            # MsgSeqNum lower than expected without PossDupFlag is a fatal
            # session error per FIX 4.4: disconnect immediately.
            result["action"] = "disconnect"
            result["error"] = (
                f"MsgSeqNum {seq} lower than expected {expected_seq} "
                "without PossDupFlag(43)=Y")
            disconnected = True
    return {
        "name": name,
        "valid": bool(results) and all(r["valid"] for r in results),
        "final_expected_seq": expected_seq,
        "disconnected": disconnected,
        "results": results,
    }
