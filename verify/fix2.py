import pathlib
p = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/ledgerguard.mjs')
src = p.read_text(encoding='utf-8')

block = (
    "function hasBadUrlChar(s) {\n"
    "  for (const ch of String(s)) {\n"
    "    const c = ch.codePointAt(0);\n"
    "    if (c <= 0x20 || c === 0x7f || c === 0xa0 || c === 0x1680 || c === 0x2028 || c === 0x2029 ||\n"
    "        c === 0x202f || c === 0x205f || c === 0x3000 || c === 0xfeff ||\n"
    "        (c >= 0x2000 && c <= 0x200a) || (c >= 0x200b && c <= 0x200f) || (c >= 0x2060 && c <= 0x2064)) return true;\n"
    "  }\n"
    "  return false;\n"
    "}\n"
)

lines = src.split('\n')
out = []
replaced_decl = False
for line in lines:
    if line.startswith('const BAD_URL_CHAR_RE ='):
        out.append(block.rstrip('\n'))
        replaced_decl = True
    else:
        out.append(line)
assert replaced_decl, 'BAD_URL decl not found'
src = '\n'.join(out)
src = src.replace('BAD_URL_CHAR_RE.test(raw)', 'hasBadUrlChar(raw)')
src = src.replace('BAD_URL_CHAR_RE.test(decoded)', 'hasBadUrlChar(decoded)')
assert 'BAD_URL_CHAR_RE' not in src
p.write_text(src, encoding='utf-8')
print('fix2 done, bytes', len(src.encode('utf-8')))
