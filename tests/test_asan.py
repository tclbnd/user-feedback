import subprocess, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    (d / "in.tsv").write_text("\n".join(f"k/{i:04d}\tval_{i}" for i in range(30)) + "\n", encoding="utf-8")
    r1 = subprocess.run(["./packidx_asan", "build", str(d / "in.tsv"), str(d / "out.idx3")], capture_output=True, text=True)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    r2 = subprocess.run(["./packidx_asan", "scan", str(d / "out.idx3")], capture_output=True, text=True)
    assert r2.returncode == 0, r2.stdout + r2.stderr
print("asan basic ok")
