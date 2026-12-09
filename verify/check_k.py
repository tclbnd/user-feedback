import re, pathlib
from decimal import Decimal, getcontext
getcontext().prec = 90

def primes(n):
    out = []
    cand = 2
    while len(out) < n:
        isp = True
        for p in out:
            if p * p > cand: break
            if cand % p == 0: isp = False; break
        if isp: out.append(cand)
        cand += 1
    return out

K = []
for p in primes(80):
    root = Decimal(p) ** (Decimal(1) / Decimal(3))
    frac = root - int(root)
    K.append(int(frac * (1 << 64)))

sha = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/verify/sha.js').read_text()
block = sha.split('var K512 = [')[1].split('];')[0]
got = [int(x, 16) for x in re.findall(r'0x([0-9a-fA-F]+)n', block)]
print('k count', len(got))
bad = 0
for i, (a, b) in enumerate(zip(got, K)):
    if a != b:
        bad += 1
        print('K512[%d] got %016x expected %016x' % (i, a, b))
print('constant mismatches:', bad)

for name, expected in [('H512_INIT', [0x6a09e667f3bcc908,0xbb67ae8584caa73b,0x3c6ef372fe94f82b,0xa54ff53a5f1d36f1,0x510e527fade682d1,0x9b05688c2b3e6c1f,0x1f83d9abfb41bd6b,0x5be0cd19137e2179]),
                      ('H384_INIT', [0xcbbb9d5dc1059ed8,0x629a292a367cd507,0x9159015a3070dd17,0x152fecd8f70e5939,0x67332667ffc00b31,0x8eb44a8768581511,0xdb0c2e0d64f98fa7,0x47b5481dbefa4fa4])]:
    b = sha.split('var ' + name + ' = [')[1].split('];')[0]
    g = [int(x, 16) for x in re.findall(r'0x([0-9a-fA-F]+)n', b)]
    print(name, 'ok' if g == expected else ('MISMATCH %s vs %s' % ([hex(x) for x in g], [hex(x) for x in expected])))
