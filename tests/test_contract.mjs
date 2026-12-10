import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanPolicies, auditDonorWebDist, benchmark } from '../bloodguard.mjs';

const policy = (over) => ({ id: 'p', centerCode: 'C1', ...over });

test('dispatchSyncUrl rejects relative, non-https, credentials, localhost and internal ranges', () => {
  const bad = [
    '/relative', '//host/x', 'http://a.example/', 'https://user:pw@host.example/',
    'https://localhost/', 'https://host.local/', 'https://host.internal/x',
    'https://h.home.arpa/', 'https://10.1.2.3/', 'https://127.0.0.1/', 'https://192.168.0.9/',
    'https://172.16.0.1/', 'https://169.254.1.1/', 'https://100.64.0.1/', 'https://0.0.0.0/',
    'https://198.18.0.1/', 'https://192.0.2.5/', 'https://198.51.100.5/', 'https://203.0.113.7/',
    'https://240.0.0.1/', 'https://2130706433/', 'https://0x7f.1/', 'https://0177.0.0.1/',
    'https://[::1]/', 'https://[::]/', 'https://[fc00::1]/', 'https://[fe80::1]/',
    'https://[ff02::1]/', 'https://[::ffff:10.0.0.1]/', 'https://[64:ff9b:1::1]/',
    'https://[64:ff9b::a00:1]/', 'https://[2002:7f00::1]/', 'https://*.example.com/',
    'https://h.example/../etc', 'https://h.example/a/%2e%2e/b', 'HTTPS://h.example/%2f%2f',
  ];
  const res = cleanPolicies({ policies: bad.map((u) => policy({ dispatchSyncUrl: u })) });
  assert.equal(res.removed.addresses, bad.length);
  assert.ok(!res.config.policies.some((p) => 'dispatchSyncUrl' in p));
});

test('dispatchSyncUrl keeps uppercase scheme, public IPv6, query params and fragments', () => {
  const good = [
    'HTTPS://dispatch.hemocenter.example/api/sync',
    'https://[2606:4700:4700::1111]/hook',
    'https://host.example/path?a=..&b=%2e%2e#frag..',
    'https://host.example:8443/sync',
  ];
  const res = cleanPolicies({ policies: good.map((u) => policy({ dispatchSyncUrl: u })) });
  assert.equal(res.removed.addresses, 0);
  assert.deepEqual(res.config.policies.map((p) => p.dispatchSyncUrl), good);
});

test('guide/map URLs allow safe relative paths and https, reject traversal and backslashes', () => {
  const res = cleanPolicies({
    policies: [
      policy({ donorGuideUrl: '/guides/plasma', stationMapUrl: '/stations/a?x=1#y' }),
      policy({ donorGuideUrl: 'https://m.example/p', stationMapUrl: '/a/b%20c' }),
      policy({ donorGuideUrl: '//evil.example/', stationMapUrl: '/a/../b' }),
      policy({ donorGuideUrl: '/a/%2e%2e/b', stationMapUrl: '/a\\b' }),
      policy({ donorGuideUrl: '/a//b', stationMapUrl: 'http://insecure.example/' }),
    ],
  });
  assert.equal(res.removed.addresses, 6);
  assert.equal(res.config.policies[0].donorGuideUrl, '/guides/plasma');
  assert.equal(res.config.policies[1].donorGuideUrl, 'https://m.example/p');
});

test('bloodComponents limited to five whitelist values, ordered and de-duplicated', () => {
  const res = cleanPolicies({ policies: [policy({
    bloodComponents: [' plasma ', 'RBC', 'PLASMA', 7, null, 'BAD', 'whole', 'cryo'],
  })] });
  assert.equal(res.removed.components, 3);
  assert.deepEqual(res.config.policies[0].bloodComponents, ['PLASMA', 'RBC', 'WHOLE', 'CRYO']);
});

test('screenTier restricted to three levels, bad values removed and counted as policies', () => {
  const res = cleanPolicies({ policies: [
    policy({ screenTier: ' NAT-DUAL ' }),
    policy({ screenTier: 'quarantine-90d' }),
    policy({ screenTier: 'elisa-pro' }),
    policy({ screenTier: 9 }),
  ] });
  assert.equal(res.removed.policies, 2);
  assert.equal(res.config.policies[0].screenTier, 'nat-dual');
  assert.equal(res.config.policies[1].screenTier, 'quarantine-90d');
  assert.ok(!('screenTier' in res.config.policies[2]));
});

test('prototype-chain keys stripped recursively without polluting Object.prototype', () => {
  const payload = JSON.parse('{"__proto__":{"polluted":true},"policies":[{"constructor":{"x":1},"prototype":{},"nested":{"__proto__":false}}]}');
  const res = cleanPolicies(payload);
  assert.equal(res.removed.keys, 4);
  assert.equal({}.polluted, undefined);
  assert.ok(!('__proto__' in res.config.policies[0]));
});

test('centerHeaders: reserved keys, case collisions, illegal names, control chars and non-strings', () => {
  const res = cleanPolicies({ policies: [policy({ centerHeaders: {
    __proto__: 1,
    'X-Blood': 'a', 'x-blood': 'b',
    'Bad-Name! ': 'v',
    'X-Ctrl': 'ab\ncd',
    'X-Num': 42,
    'X-Ok': 'fine',
  } })] });
  assert.equal(res.removed.keys, 1);
  assert.equal(res.removed.headers, 5);
  assert.deepEqual(res.config.policies[0].centerHeaders, { 'X-Ok': 'fine' });
});

test('HTML sanitizer strips dangerous subtrees, handlers and styles while keeping escaped text', () => {
  const html = '<p class="note" title="t" onclick="x()">A &amp; B</p>'
    + '<script>alert(1)</script><iframe src="x"></iframe>'
    + '<svg><g/></svg><a href="#sec-1" style="x">go</a>'
    + '<a href="javascript:alert(1)">bad</a><img src="/img/a.png" alt="bag" onload="f()">'
    + '<div>price &lt; 100</div><style>body{}</style>';
  const out = cleanPolicies({ policies: [policy({ donorNoticeHtml: html })] }).config.policies[0].donorNoticeHtml;
  assert.ok(!out.includes('<script') && !out.includes('<iframe') && !out.includes('<svg') && !out.includes('<style'));
  assert.ok(!out.includes('onclick') && !out.includes('onload') && !out.includes('style='));
  assert.ok(out.includes('A &amp; B'));
  assert.ok(out.includes('price &lt; 100'));
  assert.ok(out.includes('href="#sec-1"'));
  assert.ok(!out.includes('javascript:'));
  assert.ok(out.includes('src="/img/a.png"') && out.includes('alt="bag"'));
});

test('HTML sanitizer defeats multi-layer entity obfuscation and hidden subtrees', () => {
  const html = '<p>&#x3c;script&#x3e;alert(1)&#x3c;/script&#x3e;</p>'
    + '<scr<script>ipt>x</script></scr</script>ipt><template><b>hidden</b></template>';
  const out = cleanPolicies({ policies: [policy({ deferralNoteHtml: html })] }).config.policies[0].deferralNoteHtml;
  assert.ok(!out.includes('<script>') && !out.includes('alert(1)') && !out.includes('<template'));
  assert.ok(!out.includes('<b>hidden</b>'));
});

test('CSS sanitizer keeps safe appearance declarations and removes dangerous ones', () => {
  const css = '/* c */ color: #fff; @import "x"; .a { background: red; }'
    + ' width: 100%; behavior: url(x.htc); -moz-binding: url(y);'
    + ' background: url(javascript:alert(1)); z-index: 3';
  const out = cleanPolicies({ policies: [policy({ clinicBoardCss: css })] }).config.policies[0].clinicBoardCss;
  assert.ok(out.includes('color: #fff') && out.includes('background: red') && out.includes('width: 100%'));
  assert.ok(!out.includes('@import') && !out.includes('behavior') && !out.includes('-moz-binding') && !out.includes('url('));
});

test('CSS hex escape obfuscation is normalized before filtering', () => {
  const css = 'color: red; \\62 ehavior: url(x); background: \\62 lue';
  const out = cleanPolicies({ policies: [policy({ clinicBoardCss: css })] }).config.policies[0].clinicBoardCss;
  assert.ok(!out.includes('behavior') && !out.includes('url('));
  assert.ok(out.includes('background: blue'));
});

test('duplicate bags detected within center under disguise, cross-center ignored', () => {
  const res = cleanPolicies({ policies: [
    { id: 'a', centerCode: 'C1', bags: [{ bagSerial: 'bag  2026--001' }] },
    { id: 'b', centerCode: 'C1', bags: [{ bagSerial: 'BAG-2026-001' }] },
    { id: 'c', centerCode: 'C2', bags: [{ bagSerial: 'BAG-2026-001' }] },
  ] });
  assert.deepEqual(res.duplicate_bags, [
    { centerCode: 'C1', bagSerial: 'BAG-2026-001', policies: ['a', 'b'] },
  ]);
});

test('all directed dispatch cycles enumerated with lexicographic rotation and closure', () => {
  const res = cleanPolicies({ policies: [
    { id: '1', centerCode: 'A', transferCenters: ['B'] },
    { id: '2', centerCode: 'B', transferCenters: ['C', 'A'] },
    { id: '3', centerCode: 'C', transferCenters: ['A'] },
  ] });
  assert.deepEqual(res.dispatch_cycles, [
    { centerCode: 'A', cycle: ['A', 'B', 'A'] },
    { centerCode: 'A', cycle: ['A', 'B', 'C', 'A'] },
  ]);
});

test('audit on example dist: no broken refs or SRI issues, map files never orphan-flagged', () => {
  const res = auditDonorWebDist(new URL('../examples/donor-web-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.ok(res.orphan_assets.every((f) => !f.endsWith('.map')));
});

test('audit fixture covers nested files, broken refs do not duplicate into SRI', () => {
  const res = auditDonorWebDist(new URL('./fixtures/dist', import.meta.url).pathname);
  const brokenPaths = res.broken_refs.map((b) => b.chunk + ':' + b.path).sort();
  assert.deepEqual(brokenPaths, [
    'escapedAsset:../outside.txt',
    'missingChunk:nested/gone.mjs',
  ]);
  // 缺失分片不得重复报入 sri_issues
  assert.ok(!res.sri_issues.some((s) => s.chunk === 'missingChunk'));
});

test('audit SRI classification: missing/weak/mismatch/malformed', () => {
  const res = auditDonorWebDist(new URL('./fixtures/dist', import.meta.url).pathname);
  const byChunk = Object.fromEntries(res.sri_issues.map((s) => [s.chunk, s.reason]));
  assert.equal(byChunk.noIntegrity, 'missing');
  assert.equal(byChunk.malformedSri, 'malformed');
  assert.equal(byChunk.cycB, 'weak_algorithm');
  assert.equal(byChunk.weakAndMismatch, 'mismatch');
  assert.equal(byChunk.inline, 'mismatch'); // sha256 正确但 sha384 摘要不符
  assert.ok(!('app' in byChunk));
});

test('audit orphan assets exclude manifest and source maps, sorted', () => {
  const res = auditDonorWebDist(new URL('./fixtures/dist', import.meta.url).pathname);
  assert.ok(!res.orphan_assets.includes('donor-web-manifest.json'));
  assert.ok(!res.orphan_assets.some((f) => f.endsWith('.map')));
  const sorted = [...res.orphan_assets].sort();
  assert.deepEqual(res.orphan_assets, sorted);
});

test('audit detects module import cycles with canonical rotation and closure', () => {
  const res = auditDonorWebDist(new URL('./fixtures/dist', import.meta.url).pathname);
  assert.deepEqual(res.module_cycles, [['cycA', 'cycB', 'cycA']]);
});

test('credential reverse location resolves external and charset inline maps with confirmation', () => {
  const res = auditDonorWebDist(new URL('./fixtures/dist', import.meta.url).pathname);
  const locs = res.credential_locations;
  const ext = locs.find((l) => l.file.endsWith('app.mjs'));
  assert.ok(ext);
  assert.equal(ext.line, 2);
  assert.equal(ext.column, 14);
  assert.ok(String(ext.source).endsWith('src/app.js'));
  assert.equal(ext.source_line, 1);
  assert.equal(ext.source_column, 20);
  assert.equal(ext.confirmed, true);

  const inl = locs.find((l) => l.file === 'inline.js');
  assert.ok(inl);
  assert.equal(inl.line, 1);
  assert.equal(inl.column, 12);
  assert.equal(inl.source, 'src/inline.js');
  assert.equal(inl.source_line, 1);
  assert.equal(inl.source_column, 15);
  assert.equal(inl.confirmed, true);
});

test('benchmark end-to-end on 4000 policies and 40 chunks meets contract fields', () => {
  const base = new URL('./fixtures/bench-dist', import.meta.url).pathname;
  const res = benchmark(base + '/policies.json', base);
  assert.equal(res.ok, true);
  assert.equal(res.policies, 4000);
  assert.equal(res.removed.addresses, 0);
  assert.equal(res.broken_refs, 0);
  assert.equal(res.sri_issues, 0);
  assert.ok(Number.isFinite(res.seconds) && res.seconds >= 0);
  assert.ok(res.rss_bytes > 0);
  // 40 个分片按 (i+1)%40 串联，形成一条覆盖全部节点的大环
  assert.ok(res.module_cycles >= 1);
});

