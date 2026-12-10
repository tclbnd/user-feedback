import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ranscodec"


def test_small_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        raw = d / "in.bin"
        enc = d / "out.rns"
        dec = d / "dec.bin"
        script = d / "run.txt"
        payload = (b"AAABBBCCCDDD" * 40)
        raw.write_bytes(payload)
        script.write_text(f"ENCODE {raw} {enc} AUTO 4096\nDECODE {enc} {dec}\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(script)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        rows = [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]
        assert len(rows) == 2 and rows[0]["ok"] and rows[1]["ok"], rows
        assert dec.read_bytes() == payload


if __name__ == "__main__":
    test_small_roundtrip()
    print("test_basic OK")
