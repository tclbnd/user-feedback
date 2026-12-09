import re
p = '/private/tmp/zq-single-pilot-7bluelyi/N145/work/ledgerguard.mjs'
src = open(p, encoding='utf-8').read()
new_fn = (
    "export function normalizeVoucherNo(v) {\n"
    "  return String(v == null ? '' : v)\n"
    "    .toUpperCase()\n"
    "    .replace(/[\\s\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u2064\\uFEFF]+/g, '-')\n"
    "    .replace(/-+/g, '-')\n"
    "    .replace(/^-+|-+$/g, '');\n"
    "}\n"
)
src2, n = re.subn(r"export function normalizeVoucherNo\(v\) \{[\s\S]*?\n\}\n", lambda m: new_fn, src, count=1)
assert n == 1, n
# also remove duplicate nbsp key in entity map
src2 = src2.replace("  omega: 'ω', Omega: 'Ω', nbsp: ' ', thinsp: ' ', ensp: ' ', emsp: ' ',\n",
                    "  omega: 'ω', Omega: 'Ω', thinsp: ' ', ensp: ' ', emsp: ' ',\n")
open(p, 'w', encoding='utf-8').write(src2)
print('fixed, len', len(src2))
