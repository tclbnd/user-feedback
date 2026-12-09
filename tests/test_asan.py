import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "chunkstream_asan"

# Keep temp files inside the workspace so restricted sandboxes that block
# the system temp directory still work.
_WORK_TMP = ROOT.parent / "tmp"
_WORK_TMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(_WORK_TMP)


def make_chunked(parts, ext=False):
    out = bytearray()
    for part in parts:
        hdr = f"{len(part):X};ext=1\r\n" if ext else f"{len(part):x}\r\n"
        out += hdr.encode("ascii") + part + b"\r\n"
    out += (b"000\r\nX-Check:  ok \r\n\r\n" if ext else b"0\r\n\r\n")
    return bytes(out)


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        p1 = d / "longline.http"
        long_data = b"event: big\r\nid: e1\r\ndata: " + (b"x" * 2048) + b"\r\n\r\n"
        p1.write_bytes(make_chunked([long_data], ext=False))
        r0 = subprocess.run([str(BIN), "--chunk-spec", "4096", str(p1)], capture_output=True, text=True)
        if r0.returncode != 0 or "Sanitizer" in r0.stderr or "runtime error" in r0.stderr:
            sys.exit(f"longline failed: rc={r0.returncode} err={r0.stderr[:300]}")

        p2 = d / "mixed.http"
        blob_part = b"binary: Z9\r\nABC\r\n--Z9-fake\r\n--Z9--\r\n"
        p2.write_bytes(make_chunked([long_data[:17], long_data[17:], blob_part[:13], blob_part[13:]], ext=True))
        r1 = subprocess.run([str(BIN), "--chunk-spec", "1", str(p2)], capture_output=True, text=True)
        r2 = subprocess.run([str(BIN), "--chunk-spec", "4096", str(p2)], capture_output=True, text=True)
        if r1.returncode != 0 or r2.returncode != 0 or "Sanitizer" in r1.stderr:
            sys.exit(f"mixed failed: rc1={r1.returncode} rc2={r2.returncode} err={r1.stderr[:300]}")
        if r1.stdout != r2.stdout:
            sys.exit("chunk-spec 1 vs 4096 mismatch")
    print("asan streaming checks passed")


if __name__ == "__main__":
    main()
