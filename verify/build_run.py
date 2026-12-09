import re, pathlib
V = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/verify')
W = V.parent
src = (W / 'ledgerguard.mjs').read_text(encoding='utf-8')
src = re.sub(r"^import [^\n]*\n", "", src, flags=re.M)
src = src.replace('export function ', 'function ').replace('export const ', 'const ')
cut = src.find('function main(')
assert cut != -1
core = src[:cut]
parts = [
    (V / 'prelude.js').read_text(encoding='utf-8'),
    (V / 'sha.js').read_text(encoding='utf-8'),
    core,
    (V / 'tests1.js').read_text(encoding='utf-8'),
    (V / 'tests2.js').read_text(encoding='utf-8'),
]
run = '\n;\n'.join(parts)
(V / 'run.js').write_text(run, encoding='utf-8')
print('run.js bytes', len(run.encode('utf-8')))
