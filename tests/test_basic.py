import json
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "hashjoin"


def write_tbl(path: Path, nkeys: int, rows):
    buf = bytearray(b"HJTB01\x00\x00")
    buf += struct.pack("<II", len(rows), nkeys)
    for rid, k0, k1, nmask, pay in rows:
        buf += struct.pack("<qqqIi", rid, k0, k1, nmask, pay)
    path.write_bytes(buf)


def test_small_inner_join():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        lp = d / "l.bin"
        rp = d / "r.bin"
        write_tbl(lp, 1, [(1, 10, 0, 0, 100), (2, 20, 0, 0, 200), (3, 30, 0, 0, 300)])
        write_tbl(rp, 1, [(10, 20, 0, 0, 2000), (11, 20, 0, 0, 2001), (12, 40, 0, 0, 4000)])
        sc = d / "run.txt"
        sc.write_text(f"JOIN INNER {lp} {rp} 1048576 1\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(sc)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        out = json.loads(r.stdout.strip())
        assert out["ok"] and out["total_rows"] == 2
        assert out["rows"] == [[2, 10, 200, 2000], [2, 11, 200, 2001]], out


if __name__ == "__main__":
    test_small_inner_join()
    print("test_basic OK")
