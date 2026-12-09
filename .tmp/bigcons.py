import json, os, random, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")

lines = [
    'data: {"ch":0,"delta":"Streaming token payload <think>reason step one</think> and <tool_call id=\\"t1\\" name=\\"search\\">{\\"q\\":\\"fast </tool_call> inside string\\"}</tool_call> tail 0123456789abcdef."}\n\n',
    'data: {"ch":7,"delta":"plain prose with   multiple   spaces preserved here"}\n\n',
    'data: {"ch":15,"delta":"<think>nested example: <tool_call id=\\"x\\" name=\\"y\\">{}</tool_call> stays inside think</think>"}\n\n',
    'data: {"ch":31,"delta":"<tool_call id=\\"id 9\\" name=\\"compute\\">[1,2,3,{\\"a\\":\\"b\\\\\\"c\\"}]</tool_call>"}\n\n',
    'data: {"ch":3,"delta":"unicode \\u00e9\\u4e2d\\u6587 \\ud83d\\ude00 end"}\n\n',
    ":comment line should be ignored\n\n",
    'data: {"ch":2,"delta":"split\\r\\nlines and tabs\\tend"}\n\n',
    "data: [DONE]\n\n",
    'data: {"ch":9,"delta":"life after done continues"}\n\n',
]
block = "".join(lines).encode()
target = 34 * 1024 * 1024
reps = target // len(block) + 1
data = block * reps
p = os.path.join(TMP, "bigcons.sse")
with open(p, "wb") as f:
    f.write(data)
print("size MiB %.1f" % (len(data) / 1048576.0))

def run(chunk):
    r = subprocess.run([os.path.join(ROOT, "ssejson"), "parse", p, str(chunk)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)

ref = run(0)
print("whole:", ref)
for c in [1, 2, 3, 7, 13, 64, 257, 1000, 4096, 65536]:
    got = run(c)
    assert got == ref, (c, got, ref)
print("fixed chunk sizes all identical")

# truly random cut schedule: emulate by creating prefix-fed comparison is not
# supported by CLI; random sizes still covered via many prime/random values
rnd = random.Random(99)
for _ in range(12):
    c = rnd.randrange(1, 5000)
    got = run(c)
    assert got == ref, (c, got, ref)
print("random chunk sizes all identical")