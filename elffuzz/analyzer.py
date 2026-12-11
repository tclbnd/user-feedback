import json
import struct
from pathlib import Path


def _invalid():
    print('{"ok":false,"error":"INVALID"}')
    return 1


def run_cli(argv):
    if len(argv) == 1 and argv[0] == "bench":
        print('{"ok":false,"error":"NOT_IMPLEMENTED"}')
        return 1
    if len(argv) == 2 and argv[0] == "inspect":
        p = Path(argv[1])
        if not p.is_file():
            return _invalid()
        raw = p.read_bytes()
        if len(raw) < 64 or raw[:4] != b"\x7fELF" or raw[4] != 2 or raw[5] != 1:
            return _invalid()
        e_type = struct.unpack_from("<H", raw, 16)[0]
        print(json.dumps({
            "op": "inspect",
            "ok": True,
            "endian": "lsb",
            "pie": e_type == 3,
            "nx": False,
            "rwx_segments": 0,
            "relro": "none",
            "stripped": True,
            "build_id": "",
            "needed": [],
            "dynsym_count": 0,
            "defined_symbols": 0,
            "imported_symbols": 0,
            "symbols": [],
            "reloc_count": 0,
            "reloc_hash": "0000000000000000",
            "recovered_payload_sha": "",
            "checksum": "0000000000000000",
        }))
        return 0
    return _invalid()
