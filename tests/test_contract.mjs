import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import {
  cleanResearchPolicies, auditPortalDist,
  isSafeHttpsUrl, isSafeRelativePath, sanitizeRichHtml, sanitizeWatermarkCss,
} from '../resguard.mjs';

const TEST_DIR = dirname(fileURLToPath(import.meta.url));

test('endpoint role boundaries and IP/encoding matrix', () => {
  assert.ok(isSafeHttpsUrl('https://compliance.finhub.example/feed/v2'));
  assert.ok(isSafeHttpsUrl('HTTPS://COMPLIANCE.FINHUB.EXAMPLE/feed'));
  assert.ok(isSafeHttpsUrl('https://[2606:4700:4700::1111]/'));
  assert.ok(isSafeRelativePath('/portal/reports/2026-q4.pdf'));
  for (const bad of [
    'http://example.com/', '/portal/feed', '//example.com/',
    'https://user:pass@example.com/', 'https://localhost/', 'https://x.internal/',
    'https://127.0.0.1/', 'https://10.0.0.1/', 'https://100.64.0.1/',
    'https://169.254.169.254/', 'https://0177.0.0.1/', 'https://2130706433/',
    'https://[::1]/', 'https://[fe80::1]/', 'https://[fc00::1]/',
    'https://[::ffff:127.0.0.1]/', 'https://[64:ff9b::10.0.0.1]/',
    'https://[64:ff9b:1::1]/', 'https://[2002:7f00:1::]/', 'https://[2001::1]/',
    'https://example.com/%252e%252e/etc', 'https://example.com/a/..%2f..%2f',
  ]) assert.ok(!isSafeHttpsUrl(bad), `should reject ${bad}`);
  for (const bad of ['portal/x', '//evil.com', '/a//b', '/a\\b', '/a/../b', '/a/%2e%2e/b', '/a/​/b']) {
    assert.ok(!isSafeRelativePath(bad), `relative should reject ${bad}`);
  }
});

test('clean: role-specific links, tiers, ratings, headers and prototype keys', () => {
  const cfg = JSON.parse(JSON.stringify({
    policies: [{
      id: 'p1', deskCode: 'equity-hk',
      complianceFeedUrl: '/relative/feed',
      reportPdfUrl: 'http://127.0.0.1/x.pdf',
      analystBioUrl: 'HTTPS://ANALYST.EXAMPLE/LIN',
      ratingScale: ' Buy-Hold-Sell ',
      clientTiers: [' institutional ', 'PRO_INVESTOR', 'INSTITUTIONAL', 'guest', 7],
      portalHeaders: { 'X-Foo': 'a', 'x-foo': 'b', 'X-Ok': 'c', 'X-Bad': 'a\r\nB' },
      disclaimerHtml: '<p>ok</p><script>steal()</script>',
      watermarkCss: 'color: #1f2937; behavior: url(wm.htc)',
    }],
  }));
  cfg.policies[0].portalHeaders.__proto__ = { polluted: 1 }; // 字面量设置原型
  const r = cleanResearchPolicies(cfg);
  const p = r.config.policies[0];
  assert.equal(r.removed.addresses, 2);
  assert.equal(p.complianceFeedUrl, undefined);
  assert.equal(p.reportPdfUrl, undefined);
  assert.equal(p.analystBioUrl, 'HTTPS://ANALYST.EXAMPLE/LIN');
  assert.equal(p.ratingScale, 'buy-hold-sell');
  assert.deepEqual(p.clientTiers, ['INSTITUTIONAL', 'PRO_INVESTOR']);
  assert.equal(r.removed.tiers, 2); // guest + 7
  assert.deepEqual(Object.keys(p.portalHeaders), ['X-Ok']);
  assert.equal(r.removed.headers, 3); // X-Foo/x-foo pair + CRLF entry
  assert.equal({}.polluted, undefined);
  assert.equal(p.disclaimerHtml, '<p>ok</p>');
  assert.equal(p.watermarkCss, 'color: #1f2937');

  const protoCfg = JSON.parse('{"__proto__":{"x":1},"policies":[{"portalHeaders":{"__proto__":{"y":2},"constructor":{},"prototype":{}}}]}');
  const r2 = cleanResearchPolicies(protoCfg);
  assert.equal(r2.removed.keys, 4);
  assert.equal(Object.prototype.hasOwnProperty.call(r2.config, '__proto__'), false);
});

test('rich text and watermark survive encoding/escape attacks', () => {
  assert.equal(sanitizeRichHtml('<p>A&amp;B</p><script>x()</script>'), '<p>A&amp;B</p>');
  assert.equal(sanitizeRichHtml('&amp;lt;script&amp;gt;evil()&amp;lt;/script&amp;gt;'), '');
  const out = sanitizeRichHtml('<p class="c" title="t" lang="en">x</p>' +
    '<img src="/a.png" alt="a"><a href="#sec-1">n</a>' +
    '<img src="http://127.0.0.1/b.png"><a href="javascript:alert(1)">j</a>' +
    '<svg onload="x()"><script>y()</script></svg>');
  assert.match(out, /<p class="c" title="t" lang="en">x<\/p>/);
  assert.match(out, /<img src="\/a\.png" alt="a">/);
  assert.match(out, /<a href="#sec-1">n<\/a>/);
  assert.ok(!/onload|javascript:|127\.0\.0\.1|<script|<svg/i.test(out), out);
  assert.equal(sanitizeWatermarkCss('color: #fff; /* x */ \\62 ehavior: url(w.htc)'), 'color: #fff');
  assert.equal(sanitizeWatermarkCss('@import url(e.css); color: red; url(javascript:1)'), 'color: red');
});

test('topology: normalized duplicate reports and all simple cycles', () => {
  const r = cleanResearchPolicies({ policies: [
    { id: 'a', deskCode: 'hk', reports: [{ reportCode: 'EQ-01' }], citedReports: ['eq-02'] },
    { id: 'b', deskCode: 'hk', reports: [{ reportCode: 'EQ  02' }], citedReports: ['EQ-01'] },
    { id: 'c', deskCode: 'hk', reports: [{ reportCode: 'EQ-01' }] },
    { id: 'd', deskCode: 'us', reports: [{ reportCode: 'U1' }], citedReports: ['U2', 'U3'] },
    { id: 'e', deskCode: 'us', reports: [{ reportCode: 'U2' }], citedReports: ['U3'] },
    { id: 'f', deskCode: 'us', reports: [{ reportCode: 'U3' }], citedReports: ['U1'] },
  ] });
  assert.deepEqual(r.duplicate_reports, [
    { deskCode: 'hk', reportCode: 'EQ-01', policies: ['a', 'c'] },
  ]);
  assert.deepEqual(r.citation_cycles, [
    { deskCode: 'hk', cycle: ['EQ-01', 'EQ-02', 'EQ-01'] },
    { deskCode: 'us', cycle: ['U1', 'U2', 'U3', 'U1'] },
    { deskCode: 'us', cycle: ['U1', 'U3', 'U1'] },
  ]);
});

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const vlq = (v) => { let n = Math.abs(v) << 1; if (v < 0) n |= 1; let s = ''; do { let d = n & 31; n >>= 5; if (n) d |= 32; s += B64[d]; } while (n); return s; };
const seg = (a) => a.map(vlq).join('');

test('portal audit: recursive refs, SRI classes, orphans, module cycles, sourcemap tracing', () => {
  const root = mkdtempSync(join(TEST_DIR, '.contract-tmp-'));
  try {
    mkdirSync(join(root, 'chunks'), { recursive: true });
    mkdirSync(join(root, 'assets'), { recursive: true });
    const js = "export const v = 1;\n";
    writeFileSync(join(root, 'app.mjs'), js);
    writeFileSync(join(root, 'chunks', 'sub.mjs'), 'export const s = 2;\n');
    writeFileSync(join(root, 'assets', 'a.png'), Buffer.from([1, 2, 3]));
    writeFileSync(join(root, 'extra.txt'), 'orphan');
    writeFileSync(join(root, 'app.js.map'), '{"version":3}');
    const tok = 'RES_TOK_CONTRACT0000000000000000';
    const cred = `const t='${tok}';\n//# sourceMappingURL=app.map\n`;
    writeFileSync(join(root, 'cred.mjs'), cred);
    writeFileSync(join(root, 'app.map'), JSON.stringify({
      version: 3, sources: ['src/cred.ts'], sourcesContent: [`const t='${tok}';\n`],
      mappings: seg([cred.indexOf(tok), 0, 0, cred.indexOf(tok)]),
    }));
    const sha = (alg, buf) => createHash(alg).update(buf).digest('base64');
    const manifest = { chunks: {
      app: { file: 'app.mjs', integrity: `sha256-${sha('sha256', Buffer.from(js))}`, imports: ['sub'] },
      sub: { file: 'chunks/sub.mjs', integrity: `sha384-${sha('sha384', Buffer.from('export const s = 2;\n'))}`, imports: ['app'] },
      cred: { file: 'cred.mjs', integrity: `sha256-${sha('sha256', Buffer.from(cred))}`, imports: [] },
      missing: { file: 'gone.mjs', integrity: 'sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=' },
      badalg: { file: 'app.mjs', integrity: 'sha1-deadbeef' },
      assets: { file: 'app.mjs', assets: ['assets/a.png', 'assets/missing.css', '../outside.txt'] },
    } };
    writeFileSync(join(root, 'research-portal-manifest.json'), JSON.stringify(manifest));

    const r = auditPortalDist(root);
    const paths = r.broken_refs.map((x) => `${x.chunk}:${x.path}`);
    assert.ok(paths.includes('missing:gone.mjs'));
    assert.ok(paths.includes('assets:assets/missing.css'));
    assert.ok(paths.includes('assets:../outside.txt'));
    assert.equal(r.broken_refs.length, 3, JSON.stringify(r.broken_refs));
    // 缺失文件不进 SRI；badalg 复用存在的 app.mjs -> weak_algorithm
    const reasons = Object.fromEntries(r.sri_issues.map((x) => [x.chunk, x.reason]));
    assert.equal(reasons.badalg, 'weak_algorithm', JSON.stringify(r.sri_issues));
    assert.ok(!r.sri_issues.some((x) => x.chunk === 'missing'));
    assert.deepEqual(r.orphan_assets, ['extra.txt'], JSON.stringify(r.orphan_assets));
    assert.deepEqual(r.module_cycles, [['app', 'sub', 'app']]);
    assert.equal(r.credential_locations.length, 1);
    const c = r.credential_locations[0];
    assert.equal(c.file, 'cred.mjs');
    assert.equal(c.source, 'src/cred.ts');
    assert.equal(c.source_line, 1);
    assert.equal(c.source_column, cred.indexOf(tok) + 1);
    assert.equal(c.confirmed, true, JSON.stringify(c));
  } finally {
    try { rmSync(root, { recursive: true, force: true }); } catch { /* 沙箱可能限制临时目录删除 */ }
  }
});
