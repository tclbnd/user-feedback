import json
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "hashjoin_asan"


def write_tbl(path: Path, nkeys: int, rows):
    buf = bytearray(b"HJTB01\x00\x00")
    buf += struct.pack("<II", len(rows), nkeys)
    for rid, k0, k1, nmask, pay in rows:
        buf += struct.pack("<qqqIi", rid, k0, k1, nmask, pay)
    path.write_bytes(buf)


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        lp, rp = d / "l.bin", d / "r.bin"
        lrows = [(i, i % 10, i % 3, 1 if i % 9 == 0 else 0, i) for i in range(600)]
        rrows = [(i, i % 10, i % 3, 2 if i % 11 == 0 else 0, i * 2) for i in range(600)]
        write_tbl(lp, 2, lrows)
        write_tbl(rp, 2, rrows)
        sc = d / "asan.txt"
        sc.write_text(f"JOIN INNER {lp} {rp} 65536 1\nJOIN LEFT {lp} {rp} 65536 0\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(sc)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert len(outs) == 2 and all(o["ok"] for o in outs)
    print("test_asan OK")


if __name__ == "__main__":
    main()
