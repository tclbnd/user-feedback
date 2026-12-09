import re, pathlib
ROOT = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work')
src = (ROOT / 'ledgerguard.mjs').read_text(encoding='utf-8')
# strip ESM imports (single-line)
src = re.sub(r"^import [^\n]*\n", "", src, flags=re.M)
# strip export keywords
src = src.replace('export function ', 'function ').replace('export const ', 'const ')
# cut CLI section (main + self-exec guard)
cut = src.find('function main(')
assert cut != -1
src = src[:cut]
(ROOT / 'verify' / 'ledgerguard.core.js').write_text(src, encoding='utf-8')
print('core bytes', len(src))
