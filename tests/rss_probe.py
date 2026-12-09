import json
import resource
import subprocess
import sys
from pathlib import Path

BIN = str(Path(__file__).resolve().parent.parent / "msgpackx")

p = subprocess.run([BIN, "bench"], capture_output=True, text=True)
print(p.stdout.strip())
if p.returncode != 0:
    print(p.stderr)
    sys.exit(1)
# macOS: ru_maxrss 单位为字节
rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print("peak_rss_bytes=%d (%.2f MiB)" % (rss, rss / 1024.0 / 1024.0))
d = json.loads(p.stdout)
print("throughput_ok=%s rss_ok=%s" % (d["mib_per_sec"] >= 150.0, rss <= 16 * 1024 * 1024))
