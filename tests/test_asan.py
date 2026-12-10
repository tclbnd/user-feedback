import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ranscodec_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        raw = d / "in.bin"
        enc = d / "out.rns"
        dec = d / "dec.bin"
        trunc = d / "trunc.rns"
        script = d / "run.txt"
        raw.write_bytes(bytes([(i * 17 + (i // 3)) & 0xFF for i in range(4096)]))
        script.write_text(f"ENCODE {raw} {enc} AUTO 1024\nDECODE {enc} {dec}\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(script)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        assert dec.read_bytes() == raw.read_bytes()
        data = enc.read_bytes()
        trunc.write_bytes(data[:20])
        script2 = d / "bad.txt"
        script2.write_text(f"DECODE {trunc} {d / 'bad.bin'}\n", encoding="ascii")
        r2 = subprocess.run([str(BIN), "run", str(script2)], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0
        assert "AddressSanitizer" not in r2.stderr and "UndefinedBehaviorSanitizer" not in r2.stderr, r2.stderr
        out = json.loads(r2.stdout.strip())
        assert out["ok"] is False
    print("test_asan OK")


if __name__ == "__main__":
    main()
