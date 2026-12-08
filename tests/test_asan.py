import subprocess, tempfile
from pathlib import Path
from test_basic import make_minimal_valid

with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "ok.bmd"
    p.write_bytes(make_minimal_valid())
    r = subprocess.run(["./binmod_asan", "inspect", str(p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
print("asan basic ok")
