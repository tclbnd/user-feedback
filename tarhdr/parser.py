"""Baseline minimal TAR header reader ignoring PAX, prefix, checksums, and security diagnostics."""

TYPE_MAP = {
    b"0": "file", b"\x00": "file", b"1": "hardlink", b"2": "symlink", b"5": "dir",
}


def _err(code):
    return {"op": "inspect_archive", "ok": False, "error_code": code, "entries": [], "diagnostics": []}


def _cstr(b):
    return b.split(b"\x00", 1)[0].decode("utf-8", errors="replace")


def _oct(b):
    s = b.strip(b"\x00 ").decode("ascii", errors="replace")
    return int(s, 8) if s else 0


def inspect_archive(hex_str, allow_signed_checksum=False):
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _err("INVALID_HEX")
    entries = []
    off = 0
    while off + 512 <= len(raw):
        blk = raw[off:off + 512]
        off += 512
        if blk == b"\x00" * 512:
            break
        name = _cstr(blk[0:100])
        uid = _oct(blk[108:116])
        gid = _oct(blk[116:124])
        size = _oct(blk[124:136])
        tflag = blk[156:157]
        link = _cstr(blk[157:257])
        etype = TYPE_MAP.get(tflag, "other")
        entries.append({
            "path": name,
            "type": etype,
            "size": size,
            "linkpath": link if etype in ("symlink", "hardlink") else None,
            "uid": uid,
            "gid": gid,
            "pax_keys": [],
        })
        data_blocks = (size + 511) // 512
        off += data_blocks * 512
    return {"op": "inspect_archive", "ok": True, "error_code": None, "entries": entries, "diagnostics": []}


def run_scenario(operations):
    return [inspect_archive(item["hex"], item.get("allow_signed_checksum", False)) for item in operations]
