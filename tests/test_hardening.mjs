import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { createHash } from 'node:crypto';
import {
  cleanLedgerConfig, auditFinanceUi, validateEndpoint,
  sanitizeRichHtml, cleanReportCss, normalizeVoucherNo, findSimpleCycles,
} from '../ledgerguard.mjs';

const P = 'public-https';
const S = 'site-or-https';

test('endpoint policy matrix rejects every documented attack class', () => {
  const goodP = [
    'https://erp.example.com/post',
    'https://erp.example.com:8443/cb',
    'https://api.finance.cn/callback',
    'HTTPS://ERP.EXAMPLE.COM/X',
    'https://8.8.8.8/path',
    'https://[2606:4700:4700::1111]/',
    'https://[2001:4860:4860::8888]/',
  ];
  for (const u of goodP) assert.equal(validateEndpoint(u, P), true, 'should allow ' + u);
  const badP = [
    '/vouchers/lg-1', 'http://erp.example.com/post', 'ftp://erp.example.com/x',
    'javascript:alert(1)', 'erp.example.com/path',
    'https://localhost/cb', 'https://127.0.0.1/cb', 'https://10.0.0.5/cb',
    'https://172.16.0.1/cb', 'https://192.168.1.1/cb', 'https://169.254.169.254/x',
    'https://100.64.0.1/cb', 'https://0.0.0.0/cb', 'https://240.0.0.1/cb',
    'https://2130706433/cb', 'https://0x7f000001/cb', 'https://017700000001/cb', 'https://127.1/cb',
    'https://[::1]/cb', 'https://[::]/cb', 'https://[::ffff:127.0.0.1]/cb',
    'https://[fc00::1]/cb', 'https://[fe80::1]/cb', 'https://[2001:db8::1]/cb',
    'https://[2002:7f00:1::]/cb', 'https://[2001:0:0:1::]/cb', 'https://[64:ff9b::1]/cb',
    'https://user:pass@erp.example.com/cb', 'https://user@erp.example.com/cb',
    'https://erp.example.com\\@evil.com/', 'https://erp.example.com//etc',
    'https://erp.example.com/a/../b', 'https://erp.example.com/a/..%2fb',
    'https://erp.example.com/%2e%2e/', 'https://erp.example.com/%252e%252e%252fetc',
    'https://erp.local/cb', 'https://erp.internal/cb', 'https://erp.example.test/cb',
    'https://intranet-host/cb', 'https://999.999.999.999/cb',
    'https://erp.example.com/c b', 'https://erp.example.com/cb\n',
    'https://erp.example.com/cb​',
  ];
  for (const u of badP) assert.equal(validateEndpoint(u, P), false, 'should reject ' + JSON.stringify(u));

  assert.equal(validateEndpoint('/vouchers/lg-1', S), true);
  assert.equal(validateEndpoint('/attachments/a.pdf?x=1#h', S), true);
  assert.equal(validateEndpoint('https://erp.example.com/x', S), true);
  for (const u of ['/vouchers/../etc', '/vouchers/%2e%2e/etc', '/%252e%252e%252fetc',
    '//evil.com/x', '/path\\x', '/path with space', '/vouchers//1', '/a%5cb',
    'http://127.0.0.1/x', 'http://evil.com', 'vouchers/1']) {
    assert.equal(validateEndpoint(u, S), false, 'site path should reject ' + u);
  }
});

test('rich html sanitizer keeps legal markup and purges encoded attacks', () => {
  assert.equal(sanitizeRichHtml('<p>Approved</p><script>x()</script>'), '<p>Approved</p>');
  assert.equal(sanitizeRichHtml('<p class="memo">Quarter <b>closed</b></p>'),
    '<p class="memo">Quarter <b>closed</b></p>');
  assert.equal(sanitizeRichHtml('&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;'), '');
  assert.equal(sanitizeRichHtml('<img src="/safe.png" onerror="alert(1)" alt="x">'),
    '<img src="/safe.png" alt="x">');
  assert.equal(sanitizeRichHtml('<a href="javascript:alert(1)">click</a>'), '<a>click</a>');
  assert.equal(sanitizeRichHtml('<a href="#section-1.2_x">go</a>'), '<a href="#section-1.2_x">go</a>');
  assert.equal(sanitizeRichHtml('<img src="/%2e%2e/%2e%2e/etc.png">'), '');
  assert.equal(sanitizeRichHtml('<img src="/a\\b.png">'), '');
  assert.equal(sanitizeRichHtml('<!-- c --><p style="color:red" onclick="x()">Hi</p>'), '<p>Hi</p>');
  assert.equal(sanitizeRichHtml('<svg onload="alert(1)"><script>x</script></svg><p>ok</p>'), '<p>ok</p>');
  assert.equal(sanitizeRichHtml('<![CDATA[<script>]]><!DOCTYPE html><p>x</p>'), '<p>x</p>');
  assert.equal(sanitizeRichHtml('<iframe src="javascript:x"></iframe><p>after</p>'), '<p>after</p>');
});

test('css cleaner removes escapes, comments and dangerous declarations', () => {
  assert.equal(cleanReportCss('color: #111111; behavior: url(x.htc)'), 'color: #111111');
  assert.equal(cleanReportCss('color: #111827; font-size: 14px'), 'color: #111827; font-size: 14px');
  assert.equal(cleanReportCss('col\\6fr: red; behavior: url(x)'), 'color: red');
  assert.equal(cleanReportCss('behavi\\6f r: url(x); color: red'), 'color: red');
  assert.equal(cleanReportCss('col/**/or: blue; /* c */ font-size: 12px'), 'color: blue; font-size: 12px');
  assert.equal(cleanReportCss('background: url(http://x/a.png); color: green; width: expression(alert(1));'),
    'color: green');
  assert.equal(cleanReportCss('@import url(evil.css); color: red;'), 'color: red');
  assert.equal(cleanReportCss('-moz-binding: url(x); display: block;'), 'display: block');
  assert.equal(cleanReportCss('color: javascript:alert(1)'), '');
});

test('voucher normalization and cycle enumeration', () => {
  assert.equal(normalizeVoucherNo(' vch  01 '), 'VCH-01');
  assert.equal(normalizeVoucherNo('VCH--01'), 'VCH-01');
  assert.equal(normalizeVoucherNo('VCH - 01'), 'VCH-01');
  assert.equal(normalizeVoucherNo('VCH01'), 'VCH01');
  const m = o => new Map(Object.entries(o));
  assert.deepEqual(findSimpleCycles(m({ a: ['b'], b: ['a'] })), [['a', 'b']]);
  assert.deepEqual(findSimpleCycles(m({ a: ['b'], b: ['c'], c: ['a'] })), [['a', 'b', 'c']]);
  assert.deepEqual(findSimpleCycles(m({ x: ['x'] })), [['x']]);
  assert.deepEqual(findSimpleCycles(m({ a: ['b', 'c'], b: ['d'], c: ['d'], d: ['a'] })),
    [['a', 'b', 'd'], ['a', 'c', 'd']]);
});

test('cleanLedgerConfig counts, prototype keys, duplicates and cycles', () => {
  const cfg = {
    ledgers: [
      { ledgerId: 'L1', entity: 'E1', voucherNo: 'vch--001',
        erpCallbackUrl: 'https://erp.example.com/cb', voucherViewUrl: '/vouchers/L1',
        attachmentUrl: 'http://127.0.0.1/x.pdf', signAlg: 'SM2-SM3',
        allowedCurrencies: [' cny ', 'USD', 'CNY', 'BTC', 123],
        erpHeaders: { 'X-Good': 'ok', 'x-good': 'dup', 'X-Bad\n': 'v', 'X-Num': 5,
          'X-Case': 'A', 'x-case': 'B' },
        memoHtml: '<p>Hi</p><script>bad()</script>', reportCss: 'color: #000; behavior: url(x)',
        approvalsFrom: ['L2'] },
      { ledgerId: 'L2', entity: 'E1', voucherNo: 'VCH 001',
        erpCallbackUrl: 'http://evil.com', voucherViewUrl: '//evil.com', attachmentUrl: '/ok.pdf',
        signAlg: 'rsa-sha1', allowedCurrencies: ['EUR', 'eur'], erpHeaders: { 'X-Only': 'y' },
        memoHtml: '<img src="/a.png" onerror="x()">', reportCss: 'font-size: 12px',
        approvalsFrom: ['L1'] },
      { ledgerId: 'L3', entity: 'E2', voucherNo: 'VCH-001', approvalsFrom: [] },
    ],
  };
  Object.defineProperty(cfg, '__proto__', { value: { polluted: true }, enumerable: true, configurable: true, writable: true });
  Object.defineProperty(cfg.ledgers[0].erpHeaders, '__proto__',
    { value: { x: 1 }, enumerable: true, configurable: true, writable: true });
  const res = cleanLedgerConfig(cfg);
  assert.deepEqual(res.removed, { urls: 3, currencies: 2, headers: 6, keys: 2, policies: 1 });
  assert.deepEqual(Object.keys(res.config), ['ledgers']);
  assert.equal({}.polluted, undefined);
  assert.deepEqual(res.config.ledgers[0].allowedCurrencies, ['CNY', 'USD']);
  assert.deepEqual(res.config.ledgers[1].allowedCurrencies, ['EUR']);
  assert.equal(res.config.ledgers[0].signAlg, 'sm2-sm3');
  assert.equal('signAlg' in res.config.ledgers[1], false);
  assert.deepEqual(res.config.ledgers[0].erpHeaders, {});
  assert.deepEqual(res.config.ledgers[1].erpHeaders, { 'X-Only': 'y' });
  assert.equal(res.config.ledgers[0].memoHtml, '<p>Hi</p>');
  assert.equal(res.config.ledgers[1].memoHtml, '<img src="/a.png">');
  assert.equal(res.config.ledgers[0].reportCss, 'color: #000');
  assert.deepEqual(res.duplicate_vouchers, [
    { entity: 'E1', voucherNo: 'VCH-001', ledgerIds: ['L1', 'L2'] },
  ]);
  assert.deepEqual(res.approval_cycles, [{ entity: 'E1', cycle: ['L1', 'L2'] }]);
});

// ---- SourceMap VLQ helpers (test-side ground truth) ----
const VLQ_ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function vlqEncode(n) {
  let u = n < 0 ? ((-n) << 1) | 1 : n << 1;
  let out = '';
  while (true) {
    const digit = u & 31;
    u >>= 5;
    out += u ? VLQ_ALPHA[digit | 32] : VLQ_ALPHA[digit];
    if (!u) break;
  }
  return out;
}
function encodeMappings(lines) {
  const state = { src: 0, sl: 0, sc: 0 };
  return lines.map((line) => {
    if (typeof line === 'string') return line;
    let genCol = 0;
    return line.map((seg) => {
      const dg = seg.gen - genCol;
      genCol = seg.gen;
      const vals = [dg];
      if ('src' in seg) {
        vals.push(seg.src - state.src, seg.sl - state.sl, seg.sc - state.sc);
        state.src = seg.src; state.sl = seg.sl; state.sc = seg.sc;
      }
      return vals.map(vlqEncode).join('');
    }).join(',');
  }).join(';');
}
const sri = (alg, buf) => `${alg}-${createHash(alg).update(buf).digest('base64')}`;
function posOf(text, key) {
  const idx = text.indexOf(key);
  const line = text.slice(0, idx).split('\n').length;
  const lastNl = text.lastIndexOf('\n', idx);
  return { line, column: idx - lastNl };
}

test('auditFinanceUi on generated portal: refs, SRI, orphans, cycles, maps', () => {
  const dir = mkdtempSync(join(tmpdir(), 'lg-portal-'));
  const write = (rel, content) => {
    const p = join(dir, rel);
    mkdirSync(dirname(p), { recursive: true });
    writeFileSync(p, content);
    return p;
  };
  try {
    const KEY_A = 'ERP_KEY_AAAAAAAAAAAAAAAAAAAA';
    const KEY_B = 'ERP_KEY_BBBBBBBBBBBBBBBBBBBB';
    const KEY_C1 = 'ERP_KEY_C1CCCCCCCCCCCCCCCCCC';
    const KEY_C2 = 'ERP_KEY_C2DDDDDDDDDDDDDDDDDD';
    const KEY_C3 = 'ERP_KEY_C3EEEEEEEEEEEEEEEEEE';
    const KEY_D1 = 'ERP_KEY_D1FFFFFFFFFFFFFFFFFF';
    const KEY_D2 = 'ERP_KEY_D2GGGGGGGGGGGGGGGGGG';

    const appText = "export const v = 1;\n";
    write('app.mjs', appText);
    const appDigest = sri('sha256', Buffer.from(appText));

    // external map (sha384 valid)
    const aSrc = 'gateway-a source line\nconst KA = "' + KEY_A + '";\n';
    const aSc0 = aSrc.split('\n')[1].indexOf(KEY_A);
    const aText = "// a banner\nconst cfg = { k: \"" + KEY_A + "\" };\n//# sourceMappingURL=a.mjs.map\n";
    const aPos = posOf(aText, KEY_A);
    write('shards/a.mjs', aText);
    write('shards/a.mjs.map', JSON.stringify({
      version: 3, sources: ['gateway-a.js'], sourcesContent: [aSrc], names: [],
      mappings: encodeMappings([[], [{ gen: aPos.column - 1, src: 0, sl: 1, sc: aSc0 }]]),
    }));
    const aDigest = sri('sha384', Buffer.from(aText));

    // inline charset base64 map (weak sha1 digest)
    const bSrc = 'export const KB = "' + KEY_B + '";\n';
    const bSc0 = bSrc.split('\n')[0].indexOf(KEY_B);
    const bBody = "// b\nconst kb = '" + KEY_B + "';\n";
    const bPos = posOf(bBody, KEY_B);
    const bMap = { version: 3, sources: ['gateway-b.ts'], sourcesContent: [bSrc],
      mappings: encodeMappings([[], [{ gen: bPos.column - 1, src: 0, sl: 0, sc: bSc0 }]]) };
    const bData = 'data:application/json;charset=utf-8;base64,' + Buffer.from(JSON.stringify(bMap)).toString('base64');
    const bText = bBody + '//# sourceMappingURL=' + bData + '\n';
    write('shards/b.mjs', bText);
    const bDigest = 'sha1-' + createHash('sha1').update(Buffer.from(bText)).digest('base64');

    // negative deltas + one corrupt mapping line
    const cSrc = 'aaaaaaaaaa' + KEY_C1 + '\nfill\n' + 'bbb' + KEY_C3 + '\n';
    const c1Sc0 = cSrc.split('\n')[0].indexOf(KEY_C1);
    const c3Sc0 = cSrc.split('\n')[2].indexOf(KEY_C3);
    const cText = '// c1 ' + KEY_C1 + '\n// c2 ' + KEY_C2 + '\n// c3 ' + KEY_C3 + '\ntail\n'
      + '//# sourceMappingURL=c.mjs.map\n';
    const c1Pos = posOf(cText, KEY_C1), c2Pos = posOf(cText, KEY_C2), c3Pos = posOf(cText, KEY_C3);
    write('shards/c.mjs', cText);
    write('shards/c.mjs.map', JSON.stringify({
      version: 3, sources: ['c-original.js'], sourcesContent: [cSrc], names: [],
      mappings: encodeMappings([
        [{ gen: c1Pos.column - 1, src: 0, sl: 0, sc: c1Sc0 }],
        '!!!!',
        [{ gen: c3Pos.column - 1, src: 0, sl: 2, sc: c3Sc0 }],
        [],
      ]),
    }));

    // indexed sections map
    const dText = '// d1 ' + KEY_D1 + '\nfill d\n// d2 ' + KEY_D2 + '\n//# sourceMappingURL=d.mjs.map\n';
    const d1Pos = posOf(dText, KEY_D1), d2Pos = posOf(dText, KEY_D2);
    const d1Src = 'dd1prefix' + KEY_D1, d2Src = 'dd2' + KEY_D2;
    write('shards/d.mjs', dText);
    write('shards/d.mjs.map', JSON.stringify({
      version: 3,
      sections: [
        { offset: { line: 0, column: 0 }, map: { version: 3, sources: ['d-part1.js'], sourcesContent: [d1Src],
          mappings: encodeMappings([[{ gen: d1Pos.column - 1, src: 0, sl: 0, sc: d1Src.indexOf(KEY_D1) }]]) } },
        { offset: { line: 2, column: 0 }, map: { version: 3, sources: ['d-part2.js'], sourcesContent: [d2Src],
          mappings: encodeMappings([[{ gen: d2Pos.column - 1, src: 0, sl: 0, sc: d2Src.indexOf(KEY_D2) }]]) } },
      ],
    }));
    const dMismatch = sri('sha256', Buffer.from('different-bytes'));

    // assets / orphans / maps
    write('assets/style.css', 'body{color:#111}\n');
    write('assets/orphan.js', '// orphan\n');
    write('assets/notes.txt', 'notes\n');
    write('maps/extra.map', JSON.stringify({ version: 3 }));
    write('deep/nested.mjs', 'export const n = 1;\n');

    const manifest = { chunks: {
      app: { entry: 'app.mjs', digest: appDigest, deps: ['cycB'], assets: ['assets/style.css'] },
      ext: { entry: 'shards/a.mjs', digest: aDigest, deps: [], assets: [] },
      inline: { entry: 'shards/b.mjs', digest: bDigest, deps: [], assets: [] },
      neg: { entry: 'shards/c.mjs', digest: 'sha256-MALFORMED!!!', deps: [], assets: [] },
      sect: { entry: 'shards/d.mjs', digest: dMismatch, deps: [], assets: [] },
      missing: { entry: 'nope/missing.mjs', digest: appDigest, deps: [], assets: [] },
      badasset: { entry: 'app.mjs', deps: [], assets: ['assets/missing.css'] },
      cycA: { entry: 'app.mjs', digest: appDigest, deps: ['cycB'], assets: [] },
      cycB: { entry: 'app.mjs', digest: appDigest, deps: ['cycA'], assets: [] },
      self: { entry: 'app.mjs', digest: appDigest, deps: ['self'], assets: [] },
    } };
    write('finance-ui-manifest.json', JSON.stringify(manifest));

    const res = auditFinanceUi(dir);
    assert.equal(res.ok, true);
    assert.deepEqual(res.broken_refs, [
      { chunk: 'missing', path: 'nope/missing.mjs' },
      { chunk: 'badasset', path: 'assets/missing.css' },
    ]);
    assert.deepEqual(res.sri_issues, [
      { chunk: 'inline', path: 'shards/b.mjs', reason: 'weak_algorithm' },
      { chunk: 'neg', path: 'shards/c.mjs', reason: 'malformed' },
      { chunk: 'sect', path: 'shards/d.mjs', reason: 'mismatch' },
      { chunk: 'badasset', path: 'app.mjs', reason: 'missing' },
    ]);
    assert.deepEqual(res.orphan_assets, ['assets/notes.txt', 'assets/orphan.js', 'deep/nested.mjs']);
    assert.deepEqual(res.module_cycles, [['cycA', 'cycB'], ['self']]);

    const find = (file, line) => res.credential_locations.find(c => c.file === file && c.line === line);
    const a = find('shards/a.mjs', aPos.line);
    assert.ok(a && a.confirmed === true, 'external map credential confirmed');
    assert.equal(a.source, 'gateway-a.js');
    assert.equal(a.source_line, 2);
    assert.equal(a.source_column, aSc0 + 1);
    const b = find('shards/b.mjs', bPos.line);
    assert.ok(b && b.confirmed === true, 'inline charset map credential confirmed');
    assert.equal(b.source, 'gateway-b.ts');
    assert.equal(b.source_column, bSc0 + 1);
    const c1 = find('shards/c.mjs', c1Pos.line);
    assert.ok(c1 && c1.confirmed === true && c1.source === 'c-original.js');
    assert.equal(c1.source_column, c1Sc0 + 1);
    const c2 = find('shards/c.mjs', c2Pos.line);
    assert.ok(c2 && c2.confirmed === false && c2.source === 'shards/c.mjs', 'corrupt line isolated');
    const c3 = find('shards/c.mjs', c3Pos.line);
    assert.ok(c3 && c3.confirmed === true && c3.source_line === 3 && c3.source_column === c3Sc0 + 1);
    const d1 = find('shards/d.mjs', d1Pos.line);
    assert.ok(d1 && d1.confirmed === true && d1.source === 'd-part1.js' && d1.source_column === d1Src.indexOf(KEY_D1) + 1);
    const d2 = find('shards/d.mjs', d2Pos.line);
    assert.ok(d2 && d2.confirmed === true && d2.source === 'd-part2.js' && d2.source_column === d2Src.indexOf(KEY_D2) + 1);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
