import json, os, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")
p = os.path.join(TMP, "mem.sse")

delta = ('Streaming <think>reason</think> '
         '<tool_call id="t" name="s">{"q":"x</tool_call>y"}</tool_call> tail 0123456789.')
line = b'data: ' + json.dumps({"ch": 0, "delta": delta}).encode() + b'\n\n'
n = (34 * 1024 * 1024) // len(line) + 1
with open(p, "wb") as f:
    for _ in range(n):
        f.write(line)
size = os.path.getsize(p)
print("stream MiB = %.2f" % (size / 1048576.0))

# correctness sanity
r = subprocess.run([os.path.join(ROOT, "ssejson"), "parse", p, "4096"],
                   capture_output=True, text=True)
print("parse:", r.stdout.strip())

# peak RSS via a small preload-free wrapper using resource after wait
import resource
pid = os.fork()
if pid == 0:
    os.execv(os.path.join(ROOT, "ssejson"),
             ["ssejson", "parse", p, "1"])
_, status, ru = os.wait4(pid, 0)
peak_bytes = ru.ru_maxrss  # macOS: bytes
print("child exit", os.waitstatus_to_exitcode(status))
print("peak RSS MiB = %.3f" % (peak_bytes / 1048576.0))
assert peak_bytes <= 12 * 1024 * 1024, "RSS exceeds 12 MiB"
print("RSS within 12 MiB limit")