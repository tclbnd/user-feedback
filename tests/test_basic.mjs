import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditPackage, cleanTemplates } from '../signguard.mjs';

test('ordinary workbench callback and an unsafe archive endpoint', () => {
  const value = { templates: [{ id: 'lease-2026', tenant: 'north', callbackUrl: '/callback/sign',
    archiveUrl: 'http://archive.example.com/vault', annotationHtml: '<b>逐页签章</b>' }] };
  const expected = { templates: [{ id: 'lease-2026', tenant: 'north', callbackUrl: '/callback/sign',
    annotationHtml: '<b>逐页签章</b>' }] };
  assert.deepEqual(cleanTemplates(value), { ok: true, config: expected,
    removed: { addresses: 1, headers: 0, keys: 0, policies: 0 },
    duplicate_fields: [], approval_cycles: [] });
});

test('published signing package with one annotation component', () => {
  const folder = fileURLToPath(new URL('../examples/package/', import.meta.url));
  assert.deepEqual(auditPackage(folder), { ok: true, orphan_assets: [], broken_refs: [],
    sri_issues: [], module_cycles: [], credential_locations: [] });
});

test('hostile callback and archive addresses are removed', () => {
  const mk = (callbackUrl) => ({ templates: [{ id: 't', tenant: 'x', callbackUrl }] });
  const bad = [
    '//evil.com/x', '/a/../b', '/a/%2e%2e/b', '/%252e%252e%252fetc', '/a\\b', '/%2f/evil',
    'http://a.example.com/', 'https://user@example.com/', 'https://@example.com/',
    'https://127.0.0.1/', 'https://0x7f000001/', 'https://0177.0.0.1/', 'https://2130706433/',
    'https://10.0.0.8/', 'https://172.16.1.1/', 'https://192.168.1.1/', 'https://100.64.0.9/',
    'https://169.254.0.1/', 'https://[::1]/', 'https://[::ffff:127.0.0.1]/',
    'https://[64:ff9b::7f00:1]/', 'https://[2002::1]/', 'https://[2001:db8::1]/',
    'https://[fc00::1]/', 'https://localhost/', 'https://svc.internal/', 'https://a.corp./',
    'https://example.com/a/%2e%2e/b',
  ];
  for (const url of bad) {
    const r = cleanTemplates(mk(url));
    assert.equal(r.config.templates[0].callbackUrl, undefined, url);
    assert.equal(r.removed.addresses, 1, url);
  }
  const good = ['/callback/sign', 'https://hooks.example.com/x', 'https://8.8.8.8/cb',
    'https://[2606:4700::1]/cb'];
  for (const url of good) {
    const r = cleanTemplates(mk(url));
    assert.equal(r.config.templates[0].callbackUrl, url, url);
    assert.equal(r.removed.addresses, 0, url);
  }
});

test('reserved keys, header folding and hash policies', () => {
  const input = JSON.parse(`{"templates":[{"id":"t","tenant":"x",
    "callbackHeaders":{"X-A":"1","x-a":"2","Keep":"3","__proto__":{"p":1}},
    "policy":{"hashAlgorithm":"SHA 384","constructor":1},
    "meta":{"prototype":true}}]}`);
  const r = cleanTemplates(input);
  assert.deepEqual(r.config.templates[0].callbackHeaders, { Keep: '3' });
  assert.deepEqual(r.config.templates[0].policy, { hashAlgorithm: 'sha384' });
  assert.deepEqual(r.config.templates[0].meta, {});
  assert.deepEqual(r.removed, { addresses: 0, headers: 2, keys: 3, policies: 0 });
  const weak = cleanTemplates({ policy: { hashAlgorithm: 'sha1' } });
  assert.deepEqual(weak.config, { policy: {} });
  assert.equal(weak.removed.policies, 1);
});

test('annotation html is sanitized without hurting legit text', () => {
  const r = cleanTemplates({ templates: [{
    id: 't', tenant: 'x',
    annotationHtml: '<p>条款<!-- 内部 --!>有效<script>alert(1)</script><a href="&amp;#106;avascript:x">链</a></p>',
    summaryHtml: '<svg><foreignObject><div>x</div></foreignObject></svg>正文<a href="#sec.1">锚</a>',
    sealStyle: 'color:navy;font-weight:700;color:gold;width:100px;text-align:center',
  }] });
  const t = r.config.templates[0];
  assert.equal(t.annotationHtml, '<p>条款有效<a>链</a></p>');
  assert.equal(t.summaryHtml, '正文<a href="#sec.1">锚</a>');
  assert.equal(t.sealStyle, 'color:gold;font-weight:700;text-align:center;');
});

test('duplicate fields and approval cycles per tenant', () => {
  const r = cleanTemplates({ templates: [
    { id: 'a', tenant: 'x', fields: [{ code: 'lease - start' }], blocks: ['b'] },
    { id: 'b', tenant: 'x', fields: [{ code: 'LEASE-START' }], blocks: ['a'] },
    { id: 'c', tenant: 'x', blocks: ['c'] },
    { id: 'd', tenant: 'y', fields: [{ code: 'LEASE-START' }] },
  ] });
  assert.deepEqual(r.duplicate_fields, [{ tenant: 'x', code: 'LEASE-START', templates: ['a', 'b'] }]);
  assert.deepEqual(r.approval_cycles, [['a', 'b', 'a'], ['c', 'c']]);
});

test('package audit flags orphans, broken refs, sri issues and cycles', () => {
  const dir = mkdtempSync(join(tmpdir(), 'signguard-'));
  mkdirSync(join(dir, 'chunks'));
  writeFileSync(join(dir, 'a.js'), 'export const a = 1;\n');
  writeFileSync(join(dir, 'orphan.txt'), 'orphan\n');
  writeFileSync(join(dir, 'chunks', 'b.js'), 'export const b = 1;\n');
  symlinkSync(join(dir, 'a.js'), join(dir, 'link.js'));
  const manifest = {
    entries: {
      good: { file: 'a.js', integrity: 'sha256-A37NHbOMIwwkh4fmD9e/wMsBAbGHtZU1tudIO+di01A=' },
      weak: { file: 'a.js', integrity: 'md5-deadbeef' },
      noint: { file: 'a.js' },
      bad: { file: 'a.js', integrity: 'sha256-AAAA' },
      link: { file: 'link.js' },
      ghost: { file: 'missing.js' },
      esc: { file: '../escape.js' },
    },
    modules: {
      m1: { file: 'chunks/b.js', imports: ['m2'] },
      m2: { file: 'chunks/b.js', imports: ['m1', 'm3'] },
    },
    flows: { f: { entry: 'nope', components: { c: 'm3' }, assets: ['missing.txt'] } },
  };
  writeFileSync(join(dir, 'signing-package.json'), JSON.stringify(manifest));
  const r = auditPackage(dir);
  assert.equal(r.ok, true);
  assert.deepEqual(r.orphan_assets, ['orphan.txt']);
  const kinds = r.broken_refs.map((x) => x.kind);
  assert.ok(kinds.includes('invalid_path'));
  assert.ok(kinds.includes('missing_file'));
  assert.ok(kinds.includes('unknown_entry'));
  assert.ok(kinds.includes('unknown_module'));
  const sriKinds = r.sri_issues.map((x) => x.kind).sort();
  assert.deepEqual(sriKinds, ['malformed', 'missing', 'weak']);
  assert.deepEqual(r.module_cycles, [['m1', 'm2', 'm1']]);
});

test('credential locations follow inline sourcemaps', () => {
  const dir = mkdtempSync(join(tmpdir(), 'signguard-'));
  const cred = 'SIGN_DEMO_ABCDEFGHIJKLMNOP';
  const genLine = `const k = "${cred}";`;
  const col = genLine.indexOf(cred);
  const srcLine = 'X'.repeat(16) + cred;
  const map = {
    version: 3,
    sources: ['src/orig.ts'],
    sourcesContent: [`a\nb\n${srcLine}\n`],
    mappings: `A,${vlqSeg([col, 0, 2, 16])}`,
  };
  const b64 = Buffer.from(JSON.stringify(map), 'utf8').toString('base64');
  writeFileSync(join(dir, 'gen.js'), `${genLine}\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,${b64}\n`);
  writeFileSync(join(dir, 'signing-package.json'), JSON.stringify({
    entries: { e: { file: 'gen.js', integrity: 'sha256-' + 'A'.repeat(43) + '=' } },
  }));
  const r = auditPackage(dir);
  assert.deepEqual(r.credential_locations, [{
    file: 'gen.js', line: 1, column: col, source: 'src/orig.ts',
    source_line: 3, source_column: 16, confirmed: true,
  }]);
});

const B64C = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function vlq(v) {
  let x = v < 0 ? ((-v) << 1) | 1 : v << 1;
  let out = '';
  for (;;) {
    let d = x & 31;
    x >>= 5;
    if (x) d |= 32;
    out += B64C[d];
    if (!x) return out;
  }
}
function vlqSeg(fields) {
  return fields.map(vlq).join('');
}

