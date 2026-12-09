import json
import resource
import subprocess
import sys
import time
from pathlib import Path

BIN = str(Path(__file__).resolve().parent.parent / "tlsrec")

# 多跑几轮取最大峰值, 避免单次抖动
peak = 0
for _ in range(5):
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    r = subprocess.run([BIN, "bench"], capture_output=True, text=True)
    if r.returncode != 0:
        print("bench failed:", r.stderr)
        sys.exit(1)
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    peak = max(peak, after - before, after)
    out = json.loads(r.stdout.strip())

# macOS ru_maxrss 单位为字节
peak_mib = peak / (1024.0 * 1024.0)
print(json.dumps(out))
print("peak_rss_bytes=%d peak_rss_mib=%.3f" % (peak, peak_mib))
print("throughput_ok=%s memory_ok=%s"
      % (out["mib_per_sec"] >= 150.0, peak_mib <= 16.0))
sys.exit(0 if (out["mib_per_sec"] >= 150.0 and peak_mib <= 16.0) else 1)
