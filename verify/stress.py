import json, re, pathlib
V = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/verify')
W = V.parent

safe_paras = ''.join(
    '<p class="note">Quarter <b>closed</b> item %d with <a href="#sec-%d">anchor</a> and '
    '<img src="/vouchers/%d.png" alt="v%d"> details <i>italic</i> <span>span</span> '
    '<table><tr><td>%d</td><td>ok</td></tr></table></p>' % (k, k % 50, k, k, k)
    for k in range(12)
)
attack_tail = (
    '<script>alert(1)</script>'
    '<img src="/x.png" onerror="alert(2)">'
    '<a href="javascript:alert(3)">x</a>'
    '<!-- c --><svg onload="alert(4)"></svg>'
    '&amp;lt;script&amp;gt;alert(5)&amp;lt;/script&amp;gt;'
)
css_safe = ''.join('color: #%06x; font-size: %dpx; margin: %dpx; padding: %dpx; ' %
                    (0x100000 + k * 12345, 12 + k % 8, k % 20, k % 10) for k in range(40))
css_attack = 'behavior: url(x.htc); -moz-binding: url(b); background: url(http://e/a.png); color: expression(1); col\\6fr: red; /* x */ font-size: 99px; @import url(e.css);'

ledgers = []
for i in range(4000):
    ledgers.append({
        'ledgerId': 'lg-stress-%05d' % i,
        'entity': ['cn-hq', 'us-west', 'eu-central', 'sg-apac'][i % 4],
        'voucherNo': 'VCH-STRESS-%05d' % i,
        'erpCallbackUrl': 'https://erp.example.com/cb/%d' % i if i % 9 else 'https://10.1.2.3/cb',
        'voucherViewUrl': '/vouchers/stress/%d' % i,
        'attachmentUrl': 'https://files.example.com/a/%d.pdf' % i,
        'signAlg': 'ed25519' if i % 4 else 'md5-weak',
        'allowedCurrencies': ['CNY', 'USD', 'EUR', 'GBP', 'JPY', 'HKD', 'SGD'] + (['BTC'] if i % 13 == 0 else []),
        'erpHeaders': {'X-Entity': 'e', 'X-Trace': 't-%d' % i, 'X-Dup': 'a', 'x-dup': 'b',
                       'X-Note': 'v' * 64},
        'memoHtml': safe_paras + attack_tail,
        'footnoteHtml': '<p>Footnote %d</p>' % i + safe_paras[:400] + attack_tail,
        'reportCss': css_safe + css_attack,
        'approvalsFrom': ['lg-stress-%05d' % ((i + 1) % 4000)] if i % 200 == 0 else [],
    })
cfg_path = V / 'fixtures' / 'stress-ledgers.json'
cfg_path.write_text(json.dumps({'ledgers': ledgers}), encoding='utf-8')
print('stress json MB', round(cfg_path.stat().st_size / 1e6, 2))

src = (W / 'ledgerguard.mjs').read_text(encoding='utf-8')
src = re.sub(r"^import [^\n]*\n", "", src, flags=re.M)
src = src.replace('export function ', 'function ').replace('export const ', 'const ')
core = src[:src.find('function main(')]
snippet = (
    "var __cfg = JSON.parse(read('%s'));\n"
    "var __t = Date.now();\n"
    "var __r = cleanLedgerConfig(__cfg);\n"
    "print('STRESS clean ms=' + (Date.now() - __t) + ' ledgers=' + __r.config.ledgers.length +\n"
    "  ' removed=' + JSON.stringify(__r.removed) + ' dup=' + __r.duplicate_vouchers.length + ' cycles=' + __r.approval_cycles.length);\n"
) % str(cfg_path)
(V / 'stress.js').write_text(core + '\n' + snippet, encoding='utf-8')
print('stress.js bytes', (V / 'stress.js').stat().st_size)
