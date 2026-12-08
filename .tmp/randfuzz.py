import os, random, subprocess, sys
sys.path.insert(0, 'tests')
from test_fuzz import build_container, raw_block, entry, make_bloom
random.seed(32)
bins = ['./packidx', './packidx_asan']
env = dict(os.environ, ASAN_OPTIONS='detect_leaks=0:abort_on_error=1')
def base_valid():
    e = [entry(0, 'apple', '1'), entry(4, 'ication', '2'), entry(0, 'banana', '3')]
    b1 = raw_block(e)
    b2 = raw_block([entry(0, 'zebra', '9')])
    bloom = make_bloom(16, b'\x0f\x00')
    return build_container([b1, b2], bloom=bloom)[0]
def mutate(d):
    d = bytearray(d)
    for _ in range(random.randint(1, 4)):
        n = len(d)
        op = random.random()
        if op < 0.45 and n > 8:
            i = random.randrange(8, n)
            d[i] ^= 1 << random.randrange(8)
        elif op < 0.6 and n > 48:
            del d[random.randrange(8, n):]
        elif op < 0.72:
            d.insert(random.randrange(n), random.randrange(256))
        elif op < 0.85:
            i = random.randrange(n)
            j = min(n, i + random.randrange(1, 9))
            for k in range(i, j): d[k] = 0
        else:
            i = random.randrange(n)
            j = min(n, i + random.randrange(1, 9))
            for k in range(i, j): d[k] = 0xFF
    return bytes(d)
crashes = 0
checked = 0
for rnd in range(400):
    blob = mutate(base_valid())
    p = '.tmp/fuzz/rand.idx3'
    open(p, 'wb').write(blob)
    for b in bins:
        r = subprocess.run([b, 'scan', p], capture_output=True, text=True, env=env)
        checked += 1
        if r.returncode not in (0, 1) or bool(r.stderr.strip()):
            crashes += 1
            print('CRASH', b, r.returncode, r.stdout[:120], r.stderr[:300])
print('ran', checked, 'process invocations, crashes =', crashes)
sys.exit(1 if crashes else 0)
