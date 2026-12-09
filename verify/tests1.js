// ---- SHA shim known-answer tests ----
eq('sha256 kat', createHash('sha256').update(utf8Encode('abc')).digest('hex'),
  'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
eq('sha384 kat', createHash('sha384').update(utf8Encode('abc')).digest('hex'),
  'cb00753f45a35e8bb5a03d699ac65007272c32ab0eded1631a8b605a43ff5bed8086072ba1e7cc2358baeca134c825a7');
eq('sha512 kat', createHash('sha512').update(utf8Encode('abc')).digest('hex'),
  'ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f');

// ---- endpoint validation vectors ----
var ZWSP = String.fromCharCode(0x200b);
var urlVectors = [
  // [url, policy, expected]
  ['https://erp.example.com/post', 'P', true],
  ['https://erp.example.com:8443/cb', 'P', true],
  ['https://api.finance.cn/callback', 'P', true],
  ['HTTPS://ERP.EXAMPLE.COM/X', 'P', true],
  ['https://erp.example.com/a?b=1&c=2#h', 'P', true],
  ['https://8.8.8.8/path', 'P', true],
  ['https://1.1.1.1/', 'P', true],
  ['https://[2606:4700:4700::1111]/', 'P', true],
  ['https://[2001:4860:4860::8888]/', 'P', true],
  ['https://erp.example.com/%2e%2e/', 'P', false],
  ['https://erp.example.com/%252e%252e%252fetc', 'P', false],
  ['/vouchers/lg-1', 'P', false],
  ['/relative/path', 'P', false],
  ['http://erp.example.com/post', 'P', false],
  ['ftp://erp.example.com/x', 'P', false],
  ['javascript:alert(1)', 'P', false],
  ['erp.example.com/path', 'P', false],
  ['https://localhost/cb', 'P', false],
  ['https://127.0.0.1/cb', 'P', false],
  ['http://127.0.0.1/cb', 'P', false],
  ['https://10.0.0.5/cb', 'P', false],
  ['https://172.16.0.1/cb', 'P', false],
  ['https://192.168.1.1/cb', 'P', false],
  ['https://169.254.169.254/latest/meta-data', 'P', false],
  ['https://100.64.0.1/cb', 'P', false],
  ['https://0.0.0.0/cb', 'P', false],
  ['https://240.0.0.1/cb', 'P', false],
  ['https://2130706433/cb', 'P', false],
  ['https://0x7f000001/cb', 'P', false],
  ['https://017700000001/cb', 'P', false],
  ['https://127.1/cb', 'P', false],
  ['https://[::1]/cb', 'P', false],
  ['https://[::]/cb', 'P', false],
  ['https://[::ffff:127.0.0.1]/cb', 'P', false],
  ['https://[fc00::1]/cb', 'P', false],
  ['https://[fd00::1]/cb', 'P', false],
  ['https://[fe80::1]/cb', 'P', false],
  ['https://[2001:db8::1]/cb', 'P', false],
  ['https://[2002:7f00:1::]/cb', 'P', false],
  ['https://[2001:0:0:1::]/cb', 'P', false],
  ['https://[64:ff9b::1]/cb', 'P', false],
  ['https://user:pass@erp.example.com/cb', 'P', false],
  ['https://user@erp.example.com/cb', 'P', false],
  ['https://erp.example.com\\@evil.com/', 'P', false],
  ['https://erp.example.com//etc', 'P', false],
  ['https://erp.example.com/a/../b', 'P', false],
  ['https://erp.example.com/a/..%2fb', 'P', false],
  ['https://erp.local/cb', 'P', false],
  ['https://erp.internal/cb', 'P', false],
  ['https://erp.example.test/cb', 'P', false],
  ['https://intranet-host/cb', 'P', false],
  ['https://999.999.999.999/cb', 'P', false],
  ['https://erp.example.com/c b', 'P', false],
  ['https://erp.example.com/cb\n', 'P', false],
  ['https://erp.example.com/cb' + ZWSP, 'P', false],
  ['/vouchers/lg-1', 'S', true],
  ['/attachments/a.pdf', 'S', true],
  ['/a?x=1&y=2', 'S', true],
  ['/safe#frag', 'S', true],
  ['/vouchers/../etc', 'S', false],
  ['/vouchers/%2e%2e/etc', 'S', false],
  ['/%252e%252e%252fetc', 'S', false],
  ['//evil.com/x', 'S', false],
  ['/path\\x', 'S', false],
  ['/path with space', 'S', false],
  ['/vouchers//1', 'S', false],
  ['/a%5cb', 'S', false],
  ['https://erp.example.com/x', 'S', true],
  ['http://127.0.0.1/x', 'S', false],
  ['http://evil.com', 'S', false],
  ['vouchers/1', 'S', false],
  ['', 'S', false],
  [null, 'S', false],
];
var pMap = { P: 'public-https', S: 'site-or-https' };
var urlFailures = [];
for (var ui = 0; ui < urlVectors.length; ui++) {
  var v = urlVectors[ui];
  var got = validateEndpoint(v[0], pMap[v[1]]);
  if (got !== v[2]) urlFailures.push({ url: v[0], policy: v[1], expected: v[2], got: got });
}
eq('url vectors (' + urlVectors.length + ' cases)', urlFailures, []);

// ---- HTML sanitizer exact / safety cases ----
eq('html basic script strip', sanitizeRichHtml('<p>Approved</p><script>x()</script>'), '<p>Approved</p>');
eq('html keeps class/b', sanitizeRichHtml('<p class="memo">Quarter <b>closed</b></p>'), '<p class="memo">Quarter <b>closed</b></p>');
eq('html double entity script', sanitizeRichHtml('&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;'), '');
eq('html event+img keep src', sanitizeRichHtml('<img src="/safe.png" onerror="alert(1)" alt="x">'), '<img src="/safe.png" alt="x">');
eq('html javascript href dropped', sanitizeRichHtml('<a href="javascript:alert(1)">click</a>'), '<a>click</a>');
eq('html fragment anchor kept', sanitizeRichHtml('<a href="#section-1.2_x">go</a>'), '<a href="#section-1.2_x">go</a>');
eq('html encoded traversal img dropped', sanitizeRichHtml('<img src="/%2e%2e/%2e%2e/etc.png">'), '');
eq('html backslash img dropped', sanitizeRichHtml('<img src="/a\\b.png">'), '');
eq('html comment style event', sanitizeRichHtml('<!-- c --><p style="color:red" onclick="x()">Hi</p>'), '<p>Hi</p>');
eq('html svg subtree', sanitizeRichHtml('<svg onload="alert(1)"><script>x</script></svg><p>ok</p>'), '<p>ok</p>');
eq('html cdata doctype', sanitizeRichHtml('<![CDATA[<script>]]><!DOCTYPE html><p>x</p>'), '<p>x</p>');
var entAttr = sanitizeRichHtml('<p title="&quot; onmouseover=&quot;alert(1)">x</p>');
check('html entity attr no onmouseover', entAttr.indexOf('onmouseover') === -1 && entAttr.indexOf('>x</p>') !== -1);
eq('html nested entity tag', sanitizeRichHtml('&lt;p&gt;Hi&lt;/p&gt;'), '<p>Hi</p>');
eq('html iframe subtree', sanitizeRichHtml('<p>before</p><iframe src="javascript:x"></iframe><p>after</p>'), '<p>before</p><p>after</p>');
eq('html safe https anchor', sanitizeRichHtml('<a href="https://erp.example.com/v/1">open</a>'), '<a href="https://erp.example.com/v/1">open</a>');
eq('html bad https anchor', sanitizeRichHtml('<a href="https://127.0.0.1/">x</a>'), '<a>x</a>');
eq('html br', sanitizeRichHtml('line1<br>line2'), 'line1<br>line2');

// ---- CSS cleaner cases ----
eq('css visible test', cleanReportCss('color: #111111; behavior: url(x.htc)'), 'color: #111111');
eq('css example', cleanReportCss('color: #111827; font-size: 14px'), 'color: #111827; font-size: 14px');
eq('css hex escape prop', cleanReportCss('col\\6fr: red; behavior: url(x)'), 'color: red');
eq('css hex escape keyword', cleanReportCss('behavi\\6f r: url(x); color: red'), 'color: red');
eq('css comment obfuscation', cleanReportCss('col/**/or: blue; /* c */ font-size: 12px'), 'color: blue; font-size: 12px');
eq('css danger values', cleanReportCss('background: url(http://x/a.png); color: green; width: expression(alert(1));'), 'color: green');
eq('css import', cleanReportCss('@import url(evil.css); color: red;'), 'color: red');
eq('css moz binding', cleanReportCss('-moz-binding: url(x); display: block;'), 'display: block');
eq('css js protocol value', cleanReportCss('color: javascript:alert(1)'), '');
eq('css image-set', cleanReportCss('background: image-set(url(a.png) 1x); margin: 2px;'), 'margin: 2px');

// ---- voucher normalization ----
eq('vnorm basic', normalizeVoucherNo('VCH-01'), 'VCH-01');
eq('vnorm spaces edges', normalizeVoucherNo(' vch  01 '), 'VCH-01');
eq('vnorm double hyphen', normalizeVoucherNo('VCH--01'), 'VCH-01');
eq('vnorm spaced hyphen', normalizeVoucherNo('VCH - 01'), 'VCH-01');
eq('vnorm no separator distinct', normalizeVoucherNo('VCH01'), 'VCH01');
eq('vnorm tab/fullwidth', normalizeVoucherNo('VCH\t01　X'), 'VCH-01-X');

// ---- cycle enumeration ----
function mapAdj(obj) { var m = new Map(); for (var k in obj) m.set(k, obj[k]); return m; }
eq('cycle 2', findSimpleCycles(mapAdj({ a: ['b'], b: ['a'] })), [['a', 'b']]);
eq('cycle 3', findSimpleCycles(mapAdj({ a: ['b'], b: ['c'], c: ['a'] })), [['a', 'b', 'c']]);
eq('cycle self', findSimpleCycles(mapAdj({ x: ['x'] })), [['x']]);
eq('cycle diamond', findSimpleCycles(mapAdj({ a: ['b', 'c'], b: ['d'], c: ['d'], d: ['a'] })), [['a', 'b', 'd'], ['a', 'c', 'd']]);
eq('cycle empty', findSimpleCycles(mapAdj({ a: ['b'], b: [] })), []);
eq('cycle ignores dangling', findSimpleCycles(mapAdj({ a: ['ghost'], ghost: ['a'] })), [['a', 'ghost']]);

// ---- comprehensive cleanLedgerConfig fixture ----
var casesCfg = JSON.parse(read(VFY + '/fixtures/ledgers-cases.json'));
var cres = cleanLedgerConfig(casesCfg);
eq('cases ok', cres.ok, true);
eq('cases removed counts', cres.removed, { urls: 3, currencies: 2, headers: 6, keys: 2, policies: 1 });
eq('cases root keys stripped', Object.keys(cres.config), ['ledgers']);
check('cases prototype not polluted', ({}).polluted === undefined);
var cl0 = cres.config.ledgers[0], cl1 = cres.config.ledgers[1];
eq('cases L1 currencies', cl0.allowedCurrencies, ['CNY', 'USD']);
eq('cases L2 currencies', cl1.allowedCurrencies, ['EUR']);
eq('cases L1 signAlg', cl0.signAlg, 'sm2-sm3');
check('cases L2 bad signAlg removed', !Object.prototype.hasOwnProperty.call(cl1, 'signAlg'));
check('cases L1 bad attachment removed', !Object.prototype.hasOwnProperty.call(cl0, 'attachmentUrl'));
check('cases L2 bad callback removed', !Object.prototype.hasOwnProperty.call(cl1, 'erpCallbackUrl'));
check('cases L2 protocol-relative view removed', !Object.prototype.hasOwnProperty.call(cl1, 'voucherViewUrl'));
eq('cases L1 valid urls kept', [cl0.erpCallbackUrl, cl0.voucherViewUrl], ['https://erp.example.com/cb', '/vouchers/L1']);
eq('cases L2 safe attachment kept', cl1.attachmentUrl, '/ok.pdf');
eq('cases L1 headers emptied', cl0.erpHeaders, {});
eq('cases L2 headers kept', cl1.erpHeaders, { 'X-Only': 'y' });
eq('cases L1 memo', cl0.memoHtml, '<p>Hi</p>');
eq('cases L2 memo img', cl1.memoHtml, '<img src="/a.png">');
eq('cases L1 css', cl0.reportCss, 'color: #000');
eq('cases L2 css', cl1.reportCss, 'font-size: 12px');
eq('cases voucher raw preserved in config', cl0.voucherNo, 'vch--001');
eq('cases duplicates', cres.duplicate_vouchers, [
  { entity: 'E1', voucherNo: 'VCH-001', ledgerIds: ['L1', 'L2'] },
]);
eq('cases cycles', cres.approval_cycles, [{ entity: 'E1', cycle: ['L1', 'L2'] }]);

// ---- visible shipped test scenario ----
var visible = cleanLedgerConfig({
  ledgers: [{
    ledgerId: 'lg-1', entity: 'cn-hq', voucherNo: 'VCH-01',
    erpCallbackUrl: 'https://erp.example.com/post',
    voucherViewUrl: '/vouchers/lg-1',
    attachmentUrl: 'http://127.0.0.1/inv.pdf',
    signAlg: 'SM2-SM3',
    allowedCurrencies: [' cny ', 'USD', 'CNY', 'BTC'],
    memoHtml: '<p>Approved</p><script>x()</script>',
    reportCss: 'color: #111111; behavior: url(x.htc)',
  }],
});
eq('visible removed urls', visible.removed.urls, 1);
eq('visible removed currencies', visible.removed.currencies, 1);
eq('visible signAlg', visible.config.ledgers[0].signAlg, 'sm2-sm3');
eq('visible currencies', visible.config.ledgers[0].allowedCurrencies, ['CNY', 'USD']);
eq('visible memo', visible.config.ledgers[0].memoHtml, '<p>Approved</p>');
eq('visible css', visible.config.ledgers[0].reportCss, 'color: #111111');

// ---- prototype pollution via parsed JSON ----
var protoCfg = JSON.parse('{"__proto__":{"evil":1},"ledgers":[{"ledgerId":"z","entity":"e","voucherNo":"V1","erpHeaders":{"constructor":{"x":1},"prototype":{"y":2},"ok":"v"}}]}');
var pres = cleanLedgerConfig(protoCfg);
eq('proto keys count', pres.removed.keys, 3); // root __proto__ + header constructor + header prototype
eq('proto header cleaned', pres.config.ledgers[0].erpHeaders, { ok: 'v' });
check('proto no pollution', ({}).evil === undefined);
