import subprocess, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    raw = bytes((i * 11) & 255 for i in range(16 * 12 * 4))
    (d / "in.raw").write_bytes(raw)
    r1 = subprocess.run(["./imgchunk_asan", "encode", "16", "12", "6", str(d / "in.raw"), str(d / "out.pnx")], capture_output=True, text=True)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    r2 = subprocess.run(["./imgchunk_asan", "decode", str(d / "out.pnx"), "--dump", str(d / "out.raw")], capture_output=True, text=True)
    assert r2.returncode == 0 and (d / "out.raw").read_bytes() == raw, r2.stdout + r2.stderr
print("asan basic ok")
