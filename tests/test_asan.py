import subprocess, tempfile
from pathlib import Path
from test_basic import make_frame

with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "ok.mpx"
    p.write_bytes(make_frame(b"\x30\x00\x00\x00\x02\x01\x02"))
    r = subprocess.run(["./msgpackx_asan", "decode", str(p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
print("asan basic ok")
