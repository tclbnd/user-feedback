import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import {
  cleanReviewForms,
  auditPortalBundle,
  isSafeHttpsUrl,
  isSafeSitePath,
  sanitizeHtml,
  sanitizePrintCss,
} from '../ethicguard.mjs';

const NUL = String.fromCharCode(0);
const CRLF = String.fromCharCode(13, 10);
const ZWSP = String.fromCharCode(0x200b);

test('baseline contract from tests/test_basic.mjs', () => {
  const res = cleanReviewForms({
    forms: [{
      id: 'irb-1', facultyCode: 'MED',
      auditHookUrl: 'https://irb.example.edu/hook',
      consentDocUrl: '/consent/v3',
      committeeGuideUrl: 'http://127.0.0.1/guide',
      archiveLevel: 'CAMPUS-ONLY',
      reviewTracks: [' exempt ', 'ANNUAL', 'EXEMPT', 'fast-track'],
      consentTextHtml: '<p>Voluntary participation</p><script>x()</script>',
      reviewPrintCss: 'color: #111111; behavior: url(x.htc)',
      agendaItems: [{ protocolNo: 'IRB-2026-001' }],
    }],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.tracks, 1);
  assert.equal(res.config.forms[0].archiveLevel, 'campus-only');
  assert.deepEqual(res.config.forms[0].reviewTracks, ['EXEMPT', 'ANNUAL']);
  assert.equal(res.config.forms[0].consentTextHtml, '<p>Voluntary participation</p>');
  assert.equal(res.config.forms[0].reviewPrintCss, 'color: #111111');
});

test('endpoint matrix accepts public https and rejects internal/deformed targets', () => {
  for (const u of [
    'https://irb.example.edu/hook',
    'HTTPS://IRB.EXAMPLE.EDU/HOOK',
    'https://8.8.8.8/',
    'https://[2606:4700:4700::1111]/',
    'https://[::ffff:8.8.8.8]/',
    'https://[64:ff9b::8.8.8.8]/',
  ]) assert.ok(isSafeHttpsUrl(u), `should accept ${u}`);
  for (const u of [
    'http://irb.example.edu/',
    'https://user:pass@example.com/',
    'https://localhost/',
    'https://x.internal/',
    'https://y.home.arpa/',
    'https://127.0.0.1/',
    'https://10.0.0.1/',
    'https://192.168.1.1/',
    'https://169.254.169.254/',
    'https://100.64.0.1/',
    'https://2130706433/',
    'https://0x7f000001/',
    'https://017700000001/',
    'https://[::1]/',
    'https://[fc00::1]/',
    'https://[fe80::1]/',
    'https://[::ffff:127.0.0.1]/',
    'https://[64:ff9b::10.0.0.1]/',
    'https://[64:ff9b:1::1]/',
    'https://[2002:7f00:1::1]/',
    'https://example.com/%2e%2e/x',
    'https://example.com/%252e%252e/x',
    'https://127.0.0.1.nip.io/',
  ]) assert.ok(!isSafeHttpsUrl(u), `should reject ${u}`);
  for (const p of ['/consent/v3', '/', '/a-b_c.123']) assert.ok(isSafeSitePath(p), `path ${p}`);
  for (const p of ['consent/v3', '//evil/x', '/a//b', '/a\\b', '/a/../b', `/a${NUL}b`, `/a${ZWSP}b`, '/a/%2e%2e/b']) {
    assert.ok(!isSafeSitePath(p), `path ${JSON.stringify(p)}`);
  }
});

test('prototype keys, headers, tracks and archive levels are accounted', () => {
  const payload = JSON.parse('{"forms":[{"id":"f1","__proto__":{"polluted":1},"constructor":{},"prototype":{},"nested":{"__proto__":{}},"portalHeaders":{"__proto__":{},"X-Ok":"v"}}]}');
  const res = cleanReviewForms(payload);
  assert.equal(res.removed.keys, 5);
  assert.equal({}.polluted, undefined);
  assert.equal(res.config.forms[0].portalHeaders['X-Ok'], 'v');

  const headers = { 'X-Good': '1', 'x-good': '2', 'X-Ctrl': `a${CRLF}b`, 'X-Num': 3, 'X-Null': null, 'X-Keep': 'z' };
  headers['X-Bad' + NUL] = 'v';
  const hres = cleanReviewForms({ forms: [{ portalHeaders: headers }] });
  assert.equal(hres.removed.headers, 6);
  assert.deepEqual(hres.config.forms[0].portalHeaders, { 'X-Keep': 'z' });

  const tres = cleanReviewForms({ forms: [{ reviewTracks: ['EXEMPT', 'exempt', 'BOGUS', 1, null] }] });
  assert.deepEqual(tres.config.forms[0].reviewTracks, ['EXEMPT']);
  assert.equal(tres.removed.tracks, 3);

  const ares = cleanReviewForms({ forms: [{ archiveLevel: ' Sealed-10Y ' }, { archiveLevel: 'nope' }] });
  assert.equal(ares.config.forms[0].archiveLevel, 'sealed-10y');
  assert.equal('archiveLevel' in ares.config.forms[1], false);
  assert.equal(ares.removed.policies, 1);
});

test('html and css sanitizers neutralize disguised attacks without breaking safe content', () => {
  assert.equal(sanitizeHtml('<p>Hi</p><script>alert(1)</script><p>Bye</p>'), '<p>Hi</p><p>Bye</p>');
  assert.equal(sanitizeHtml('&amp;lt;script&amp;gt;x&amp;lt;/script&amp;gt;'), '');
  assert.equal(sanitizeHtml('<!-- c --><p>ok</p>'), '<p>ok</p>');
  assert.equal(sanitizeHtml('<img src=x onerror=alert(1)>'), '');
  assert.equal(sanitizeHtml('<img src="/a.png" alt="logo" onerror="x()">'), '<img src="/a.png" alt="logo">');
  assert.equal(sanitizeHtml('<a href="#sec-1">go</a>'), '<a href="#sec-1">go</a>');
  assert.equal(sanitizeHtml('<a href="javascript:alert(1)">x</a>'), '<a>x</a>');
  assert.equal(sanitizeHtml('<p>if a &lt; b</p>'), '<p>if a &lt; b</p>');
  assert.equal(sanitizeHtml('<p style="color:red" class="c">x</p>'), '<p class="c">x</p>');
  assert.equal(sanitizePrintCss('color: #111111; behavior: url(x.htc)'), 'color: #111111');
  const css = sanitizePrintCss('@import url(e.css); color: #000; width: 1px; width: expression(1)');
  assert.ok(css.includes('color: #000') && css.includes('width: 1px'));
  assert.ok(!/import|url\(|expression|behavior/.test(css));
});

test('faculty duplicate protocols and escalation cycles', () => {
  const res = cleanReviewForms({ forms: [
    { id: 'f2', facultyCode: 'MED', agendaItems: [{ protocolNo: ' irb-2026-001 ' }] },
    { id: 'f1', facultyCode: 'MED', agendaItems: [{ protocolNo: 'IRB-2026--001' }] },
    { id: 'a', facultyCode: 'MED', escalateTo: 'b' },
    { id: 'b', facultyCode: 'MED', escalateTo: 'c' },
    { id: 'c', facultyCode: 'MED', escalateTo: 'a' },
    { id: 'd', facultyCode: 'MED', escalateTo: 'd' },
  ] });
  assert.deepEqual(res.duplicate_protocols, [
    { facultyCode: 'MED', protocolNo: 'IRB-2026-001', forms: ['f1', 'f2'] },
  ]);
  assert.deepEqual(res.review_cycles.map((r) => r.cycle), [['a', 'b', 'c', 'a'], ['d', 'd']]);
});

test('audit shipped examples/portal-dist is clean', () => {
  const dir = fileURLToPath(new URL('../examples/portal-dist', import.meta.url));
  const res = auditPortalBundle(dir);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});

const VLQ_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function vlqEncode(n) {
  let v = n < 0 ? ((-n) << 1) | 1 : n << 1;
  let out = '';
  for (;;) {
    const d = v & 31;
    v = Math.floor(v / 32);
    out += VLQ_B64[v ? d | 32 : d];
    if (!v) return out;
  }
}
function vlqSegment(genCol, srcIdx, origLine, origCol) {
  return [genCol, srcIdx, origLine, origCol].map(vlqEncode).join('');
}
function sriValue(alg, buf) {
  return `${alg}-${createHash(alg).update(buf).digest('base64')}`;
}

test('audit recursive temp bundle: refs, SRI, orphans, cycles and credential map', () => {
  const root = mkdtempSync(join(tmpdir(), 'ethicguard-'));
  try {
    mkdirSync(join(root, 'shards'), { recursive: true });
    const cred = 'IRB_CRED_TEST0000000000000001';
    const script = `const LEAK = "${cred}";\n//# sourceMappingURL=app.mjs.map\n`;
    const original = `const secret = '${cred}';\n`;
    const map = {
      version: 3,
      sources: ['app.ts'],
      sourcesContent: [original],
      mappings: vlqSegment(14, 0, 0, original.indexOf(cred)),
    };
    const a = 'export const a = 1;\n';
    const b = 'export const b = 2;\n';
    writeFileSync(join(root, 'app.mjs'), script);
    writeFileSync(join(root, 'app.mjs.map'), JSON.stringify(map));
    writeFileSync(join(root, 'shards/a.mjs'), a);
    writeFileSync(join(root, 'shards/b.mjs'), b);
    writeFileSync(join(root, 'orphan.js'), 'console.log(1);\n');
    const manifest = { bundles: {
      main: {
        file: 'app.mjs',
        integrity: [sriValue('sha256', script), sriValue('sha384', script), sriValue('sha512', script)].join(' '),
        imports: ['a', 'b'],
        assets: ['missing-asset.png'],
      },
      a: { file: 'shards/a.mjs', integrity: sriValue('sha256', a), imports: ['b'] },
      b: { file: 'shards/b.mjs', integrity: sriValue('sha256', b), imports: ['a'] },
      broken: { file: 'nope.mjs' },
    } };
    writeFileSync(join(root, 'irb-portal-manifest.json'), JSON.stringify(manifest));

    const res = auditPortalBundle(root);
    assert.deepEqual(res.broken_refs, [
      { bundle: 'main', path: 'missing-asset.png' },
      { bundle: 'broken', path: 'nope.mjs' },
    ]);
    assert.deepEqual(res.sri_issues, []);
    assert.deepEqual(res.orphan_assets, ['orphan.js']);
    assert.deepEqual(res.module_cycles, [['a', 'b', 'a']]);
    assert.deepEqual(res.credential_locations, [{
      file: 'app.mjs', line: 1, column: 15,
      source: 'app.ts', source_line: 1,
      source_column: original.indexOf(cred) + 1, confirmed: true,
    }]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('audit SRI taxonomy classifies weak, malformed and mismatch', () => {
  const root = mkdtempSync(join(tmpdir(), 'ethicguard-sri-'));
  try {
    writeFileSync(join(root, 'good.js'), 'hello');
    writeFileSync(join(root, 'bad.js'), 'hello');
    const wrong = sriValue('sha256', Buffer.from('different'));
    const manifest = { bundles: {
      good: { file: 'good.js', integrity: sriValue('sha256', Buffer.from('hello')) },
      weak: { file: 'good.js', integrity: 'sha1-' + createHash('sha1').update('hello').digest('base64') },
      malformed: { file: 'good.js', integrity: 'sha256-abc' },
      mismatch: { file: 'bad.js', integrity: wrong },
    } };
    writeFileSync(join(root, 'irb-portal-manifest.json'), JSON.stringify(manifest));
    const res = auditPortalBundle(root);
    const reasons = Object.fromEntries(res.sri_issues.map((i) => [i.bundle, i.reason]));
    assert.equal(reasons.good, undefined);
    assert.equal(reasons.weak, 'weak_algorithm');
    assert.equal(reasons.malformed, 'malformed');
    assert.equal(reasons.mismatch, 'mismatch');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

