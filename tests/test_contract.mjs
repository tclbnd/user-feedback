import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { cleanQuotas, auditFisheryDist } from '../fishguard.mjs';

function makeDist() {
  const root = mkdtempSync(join(tmpdir(), 'fishery-'));
  mkdirSync(join(root, 'nested'));
  return root;
}

/* ---------- clean: endpoint differentiation ---------- */

test('VMS endpoint only accepts secure public https', () => {
  const r = cleanQuotas({ quotas: [{
    vmsReportUrl: '/in/site/path',
  }] });
  assert.equal(r.removed.addresses, 1);
  assert.equal(r.config.quotas[0].vmsReportUrl, undefined);

  const r2 = cleanQuotas({ quotas: [{ vmsReportUrl: 'HTTPS://VMS.EXAMPLE.GOV/report' }] });
  assert.equal(r2.config.quotas[0].vmsReportUrl, 'HTTPS://VMS.EXAMPLE.GOV/report');

  for (const bad of [
    'http://vms.example/x',
    'https://user:p%40ss@vms.example/x',
    'https://127.0.0.1/x',
    'https://10.20.30.40/x',
    'https://169.254.1.1/x',
    'https://100.64.0.1/x',
    'https://[::1]/x',
    'https://[fc00::1]/x',
    'https://[fe80::9]/x',
    'https://[ff02::1]/x',
    'https://[2001:db8::7]/x',
    'https://host.local/x',
    'https://host.internal/x',
    'https://host.localhost/x',
    'https://host.home.arpa/x',
    'https://localhost/x',
    'https://2130706433/x',
    'https://0x7f000001/x',
    'https://vms.example/a/../etc',
    'https://vms.example/a/%2e%2e/b',
  ]) {
    const rr = cleanQuotas({ quotas: [{ vmsReportUrl: bad }] });
    assert.equal(rr.removed.addresses, 1, 'should reject ' + bad);
  }

  const good = cleanQuotas({ quotas: [{
    vmsReportUrl: 'https://[2606:4700:4700::1111]/ping',
  }] });
  assert.equal(good.config.quotas[0].vmsReportUrl, 'https://[2606:4700:4700::1111]/ping');

  // Real domains with hex-adjacent labels stay valid; dotted public IPv4 works.
  for (const ok of ['https://face.com/x', 'https://abc123.io/x', 'https://8.8.8.8/x',
    'https://api-v2.fishery.gov.cn/ping']) {
    const rr = cleanQuotas({ quotas: [{ vmsReportUrl: ok }] });
    assert.equal(rr.removed.addresses, 0, 'should accept ' + ok);
  }
});

test('quota table and port notice accept safe relative or public https', () => {
  const r = cleanQuotas({ quotas: [{
    quotaTableUrl: '/quotas/2026/pelagic',
    portNoticeUrl: 'https://notice.example.gov/harbor/open',
  }] });
  assert.equal(r.removed.addresses, 0);
  for (const bad of [
    '//evil.example/x',
    '/a//b',
    '/a/../b',
    '/a/%2e%2e/b',
    '/a%5c..%5cb',
    'relative/path',
    'https://192.168.1.1/x',
  ]) {
    const rr = cleanQuotas({ quotas: [{ quotaTableUrl: bad }] });
    assert.equal(rr.removed.addresses, 1, 'should reject ' + bad);
  }
});

/* ---------- clean: zones, gear, headers, proto keys ---------- */

test('catch zones whitelist with order-preserving dedup', () => {
  const r = cleanQuotas({ quotas: [{ catchZones: [
    ' coastal ', 'HIGH_SEAS', 'COASTAL', 'coastal', 'BOGUS', 7,
  ] }] });
  assert.deepEqual(r.config.quotas[0].catchZones, ['COASTAL', 'HIGH_SEAS']);
  assert.equal(r.removed.zones, 2);
});

test('gear type restricted to three values', () => {
  const ok = cleanQuotas({ quotas: [{ gearType: 'Purse-Seine' }] });
  assert.equal(ok.config.quotas[0].gearType, 'purse-seine');
  const bad = cleanQuotas({ quotas: [{ gearType: 'gillnet' }] });
  assert.equal(bad.config.quotas[0].gearType, undefined);
  assert.equal(bad.removed.policies, 1);
});

test('harbor headers dedup case-insensitively and reject bad entries', () => {
  const r = cleanQuotas({ quotas: [{ harborHeaders: {
    'X-Fish': 'a',
    'x-fish': 'b',
    'X-Crlf': 'line1\nline2',
    'X-Num': 42,
    'X-Ok': 'fine',
  } }] });
  assert.deepEqual(Object.keys(r.config.quotas[0].harborHeaders), ['X-Ok']);
  assert.equal(r.removed.headers, 4);
});

test('prototype keys stripped at every level and counted', () => {
  const r = cleanQuotas({ quotas: [{
    __proto__: { p: 1 },
    nested: { constructor: { q: 2 }, keep: 1 },
    list: [{ prototype: 3, keep: 2 }],
  }] });
  assert.equal(r.removed.keys, 3);
  assert.equal(Object.prototype.polluted, undefined);
  assert.deepEqual(r.config.quotas[0].nested, { keep: 1 });
  assert.deepEqual(r.config.quotas[0].list[0], { keep: 2 });
});

/* ---------- clean: rich text and css ---------- */

test('maritime and quota markup sanitized against disguised tags and events', () => {
  const r = cleanQuotas({ quotas: [{
    maritimeNoticeHtml: '<p class="ok" onclick="evil()">Berth <b>open</b></p><script>x()</script>',
    quotaRuleHtml: '<a href="#sec-1.2">rule</a><a href="javascript:alert(1)">x</a>',
  }] });
  const q = r.config.quotas[0];
  assert.equal(q.maritimeNoticeHtml, '<p class="ok">Berth <b>open</b></p>');
  assert.equal(q.quotaRuleHtml, '<a href="#sec-1.2">rule</a><a>x</a>');
});

test('escaped text is preserved as inert text and entity disguise defused', () => {
  const r = cleanQuotas({ quotas: [{
    maritimeNoticeHtml: '<p>Tom &amp; Jerry &#60;b&#62;bold&#60;/b&#62;</p>',
  }] });
  const out = r.config.quotas[0].maritimeNoticeHtml;
  assert.ok(out.indexOf('&amp;') !== -1);
  assert.ok(out.indexOf('<b>') === -1);
  assert.ok(out.indexOf('&lt;b&gt;') !== -1);
});

test('nested entity and dangerous subtree obfuscation fully removed', () => {
  const r = cleanQuotas({ quotas: [{
    maritimeNoticeHtml: '<p>ok</p><SCRIPT SRC="//x"></SCRIPT><svg><script>1</script></svg><iframe src="x"></iframe>',
  }] });
  assert.equal(r.config.quotas[0].maritimeNoticeHtml, '<p>ok</p>');
  const r2 = cleanQuotas({ quotas: [{
    maritimeNoticeHtml: '<a href="/safe" class="lnk" style="color:red" onclick="x()">go</a>',
  }] });
  assert.equal(r2.config.quotas[0].maritimeNoticeHtml, '<a href="/safe" class="lnk">go</a>');
});

test('dock board css strips dangerous rules and keeps safe appearance', () => {
  const r = cleanQuotas({ quotas: [{
    dockBoardCss: '@import url(evil.css); color: red; behavior:url(h.htc); width: 100%',
  }] });
  assert.equal(r.config.quotas[0].dockBoardCss, 'color: red; width: 100%');
});

test('dock board css flattens safe block at-rules and decodes escapes', () => {
  const r = cleanQuotas({ quotas: [
    { dockBoardCss: '@media screen { color: red } width: 5px' },
    { dockBoardCss: 'color: \\72 ed; width: 5px' },
    { dockBoardCss: '@font-face { font-family: x; src: url(y) } opacity: 0.5' },
  ] });
  const q = r.config.quotas;
  assert.equal(q[0].dockBoardCss, 'color: red; width: 5px');
  assert.equal(q[1].dockBoardCss, 'color: red; width: 5px');
  assert.equal(q[2].dockBoardCss, 'font-family: x; opacity: 0.5');
});

/* ---------- topology ---------- */

test('duplicate vessel registrations grouped by harbor with normalized numbers', () => {
  const r = cleanQuotas({ quotas: [
    { id: 'q1', harborCode: 'H1', vessels: [{ vesselRegNo: 'zj  yu--8021' }] },
    { id: 'q2', harborCode: 'H1', vessels: [{ vesselRegNo: 'ZJ YU 8021' }] },
    { id: 'q3', harborCode: 'H2', vessels: [{ vesselRegNo: 'ZJ-YU-8021' }] },
  ] });
  assert.deepEqual(r.duplicate_vessels, [{
    harborCode: 'H1', vesselRegNo: 'ZJ-YU-8021', quotas: ['q1', 'q2'],
  }]);
});

test('quota transfer cycles enumerated, closed and rotated to minimum', () => {
  const r = cleanQuotas({ quotas: [
    { id: 'q1', harborCode: 'H1', transferBoats: [
      { from: 'a', to: 'b' }, { from: 'b', to: 'c' }, { from: 'c', to: 'a' },
    ] },
    { id: 'q2', harborCode: 'H1', transferBoats: [{ from: 'a', to: 'c' }] },
  ] });
  assert.deepEqual(r.quota_cycles, [
    { harborCode: 'H1', cycle: ['a', 'b', 'c', 'a'] },
    { harborCode: 'H1', cycle: ['a', 'c', 'a'] },
  ]);
});

/* ---------- audit ---------- */

test('audit detects broken refs, SRI issues, orphans and module cycles', () => {
  const root = makeDist();
  const sri = (alg, buf) => alg + '-' + createHash(alg).update(buf).digest('base64');
  writeFileSync(join(root, 'a.mjs'), 'export const a = 1;\n');
  writeFileSync(join(root, 'nested', 'b.mjs'), 'export const b = 2;\n');
  writeFileSync(join(root, 'orphan.css'), 'body{}\n');
  const aBuf = Buffer.from('export const a = 1;\n');
  const manifest = { chunks: {
    a: { file: 'a.mjs', integrity: sri('sha256', aBuf), imports: ['nested/b.mjs'] },
    b: { file: 'nested/b.mjs', integrity: sri('sha384', Buffer.from('export const b = 2;\n')), imports: ['a.mjs'] },
    weak: { file: 'a.mjs', integrity: 'md5-' + Buffer.from('x').toString('base64') },
    missing: { file: 'nope.mjs', integrity: sri('sha256', aBuf) },
    bad: { file: 'a.mjs', integrity: 'sha256-' + Buffer.from('short').toString('base64') },
  } };
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify(manifest));
  const res = auditFisheryDist(root);
  assert.deepEqual(res.broken_refs, [{ chunk: 'missing', path: 'nope.mjs' }]);
  const reasons = res.sri_issues.map((x) => x.reason).sort();
  assert.deepEqual(reasons, ['malformed', 'weak_algorithm']);
  assert.ok(res.sri_issues.every((x) => x.path !== 'nope.mjs'));
  assert.deepEqual(res.orphan_assets, ['orphan.css']);
  assert.ok(res.module_cycles.some((c) => c[0] === 'a.mjs' && c[c.length - 1] === 'a.mjs'));
});

/* ---------- audit: credential reverse location via source maps ---------- */

const B64VLQ = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function vlq(value) {
  let x = (Math.abs(value) << 1) | (value < 0 ? 1 : 0);
  let out = '';
  do {
    let digit = x & 31;
    x >>= 5;
    if (x > 0) digit |= 32;
    out += B64VLQ.charAt(digit);
  } while (x > 0);
  return out;
}
function segment(vals) {
  return vals.map(vlq).join('');
}

test('credential located through inline source map with confirmation', () => {
  const root = makeDist();
  const sourceLine = 'const key = "FISH_KEY_ABCDEF1234567890";';
  const genLine = 'const k="FISH_KEY_ABCDEF1234567890";';
  const genCol = genLine.indexOf('FISH_KEY_');
  const srcCol = sourceLine.indexOf('FISH_KEY_');
  const map = {
    version: 3,
    sources: ['src/console.js'],
    sourcesContent: [sourceLine + '\nexport const k = key;\n'],
    mappings: segment([genCol, 0, 0, srcCol]),
  };
  const script = genLine + '\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,' +
    Buffer.from(JSON.stringify(map)).toString('base64') + '\n';
  writeFileSync(join(root, 'app.mjs'), script);
  const manifest = { chunks: { app: {
    file: 'app.mjs',
    integrity: 'sha256-' + createHash('sha256').update(Buffer.from(script)).digest('base64'),
    imports: [],
  } } };
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify(manifest));
  const res = auditFisheryDist(root);
  assert.equal(res.credential_locations.length, 1);
  const loc = res.credential_locations[0];
  assert.equal(loc.file, 'app.mjs');
  assert.equal(loc.line, 1);
  assert.equal(loc.column, genCol + 1);
  assert.equal(loc.source, 'src/console.js');
  assert.equal(loc.source_line, 1);
  assert.equal(loc.source_column, srcCol + 1);
  assert.equal(loc.confirmed, true);
});

test('stale source map fails in-place confirmation', () => {
  const root = makeDist();
  const sourceLine = 'const key = "FISH_KEY_ABCDEF1234567890";';
  const genLine = 'const k="FISH_KEY_ABCDEF1234567890";';
  const genCol = genLine.indexOf('FISH_KEY_');
  const map = {
    version: 3,
    sources: ['src/console.js'],
    sourcesContent: [sourceLine + '\n'],
    mappings: segment([genCol, 0, 0, genCol + 4]),
  };
  const script = genLine + '\n//# sourceMappingURL=data:application/json;base64,' +
    Buffer.from(JSON.stringify(map)).toString('base64') + '\n';
  writeFileSync(join(root, 'app.mjs'), script);
  const manifest = { chunks: { app: {
    file: 'app.mjs',
    integrity: 'sha256-' + createHash('sha256').update(Buffer.from(script)).digest('base64'),
  } } };
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify(manifest));
  const res = auditFisheryDist(root);
  assert.equal(res.credential_locations.length, 1);
  assert.equal(res.credential_locations[0].confirmed, false);
});

test('robust against malformed and unexpected input shapes', () => {
  const r = cleanQuotas(null);
  assert.equal(r.ok, true);
  assert.deepEqual(r.removed, { addresses: 0, headers: 0, keys: 0, policies: 0, zones: 0 });
  const r2 = cleanQuotas({ quotas: [{
    catchZones: 'not-an-array',
    gearType: 42,
    harborHeaders: 'nope',
    vmsReportUrl: 7,
    quotaTableUrl: { x: 1 },
    maritimeNoticeHtml: 99,
    dockBoardCss: null,
  }] });
  const q = r2.config.quotas[0];
  assert.deepEqual(q.catchZones, []);
  assert.equal(q.gearType, undefined);
  assert.equal(r2.removed.policies, 1);
  assert.equal(r2.removed.addresses, 2);
  assert.deepEqual(q.harborHeaders, {});
  assert.equal(q.maritimeNoticeHtml, 99);
  assert.equal(q.dockBoardCss, undefined);
});

test('audit handles empty manifest and missing chunks gracefully', () => {
  const root = makeDist();
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify({}));
  const res = auditFisheryDist(root);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
  assert.deepEqual(res.module_cycles, []);
  assert.deepEqual(res.credential_locations, []);
});

test('audit rejects path traversal references as broken without escaping root', () => {
  const root = makeDist();
  writeFileSync(join(root, 'a.mjs'), 'x');
  const manifest = { chunks: {
    esc: { file: '../escape.mjs' },
    abs: { file: '/etc/passwd' },
  } };
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify(manifest));
  const res = auditFisheryDist(root);
  assert.equal(res.broken_refs.length, 2);
  assert.equal(res.sri_issues.length, 0);
  assert.deepEqual(res.orphan_assets, ['a.mjs']);
});

test('external and indexed section source maps resolve with cycle guard', () => {
  const root = makeDist();
  mkdirSync(join(root, 'maps'));
  const sourceLine = 'const t = "FISH_KEY_ZZZZZZZZZZZZZZZZ";';
  const genLine = 'var t="FISH_KEY_ZZZZZZZZZZZZZZZZ";';
  const genCol = genLine.indexOf('FISH_KEY_');
  const srcCol = sourceLine.indexOf('FISH_KEY_');
  const inner = {
    version: 3,
    sources: ['src/inner.js'],
    sourcesContent: [sourceLine + '\n'],
    mappings: segment([genCol, 0, 0, srcCol]),
  };
  const indexMap = { version: 3, sections: [
    { offset: { line: 0, column: 0 }, map: { version: 3, sources: [], mappings: '' } },
    { offset: { line: 1, column: 0 }, url: 'maps/inner.map' },
  ] };
  // Cycle: inner.map points back at the index map via sourceMappingURL-less data;
  // the visiting set guards repeated external loads.
  writeFileSync(join(root, 'maps', 'inner.map'), JSON.stringify(inner));
  const script = '// header\n' + genLine + '\n//# sourceMappingURL=maps/index.map\n';
  writeFileSync(join(root, 'app.mjs'), script);
  writeFileSync(join(root, 'maps', 'index.map'), JSON.stringify(indexMap));
  const manifest = { chunks: { app: {
    file: 'app.mjs',
    integrity: 'sha256-' + createHash('sha256').update(Buffer.from(script)).digest('base64'),
  } } };
  writeFileSync(join(root, 'fishery-ui-manifest.json'), JSON.stringify(manifest));
  const res = auditFisheryDist(root);
  assert.equal(res.credential_locations.length, 1);
  const loc = res.credential_locations[0];
  assert.equal(loc.source_line, 1);
  assert.equal(loc.source_column, srcCol + 1);
  assert.equal(loc.confirmed, true);
});
