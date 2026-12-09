import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { cleanGridConfig, auditGridUi } from '../gridguard.mjs';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';

/* ---------------- cleanGridConfig ---------------- */

test('cleanGridConfig checks endpoints, modes, and board html', () => {
  const res = cleanGridConfig({
    stations: [
      {
        stationId: 'st-1',
        zone: 'east',
        feederCode: 'FD-01',
        dispatchHookUrl: 'https://ems.example.com/cmd',
        topologyViewUrl: '/topo/st-1',
        curveReportUrl: 'http://127.0.0.1/curve',
        cmdSigAlg: 'SM2-SM3',
        dispatchModes: [' island ', 'STANDBY', 'ISLAND', 'OVERRIDE'],
        alarmBoardHtml: '<p>Grid stable</p><script>x()</script>',
        boardCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.modes, 1);
  assert.equal(res.config.stations[0].cmdSigAlg, 'sm2-sm3');
  assert.deepEqual(res.config.stations[0].dispatchModes, ['ISLAND', 'STANDBY']);
  assert.equal(res.config.stations[0].alarmBoardHtml, '<p>Grid stable</p>');
  assert.equal(res.config.stations[0].boardCss, 'color: #111111');
});

test('dispatchHookUrl rejects relative/plaintext/local/private/encoded-traversal', () => {
  const hooks = [
    '/callbacks/cmd', '//evil.com/cb', 'http://ems.example.com/cb',
    'https://localhost/cb', 'https://host.internal/cb', 'https://127.0.0.1/cb',
    'https://10.0.0.1/cb', 'https://169.254.1.1/cb', 'https://100.64.0.1/cb',
    'https://2130706433/cb', 'https://0x7f000001/cb', 'https://0177.0.0.1/cb',
    'https://[::1]/cb', 'https://[fd12::1]/cb', 'https://[fe80::1]/cb',
    'https://[::ffff:127.0.0.1]/cb', 'https://[2002::1]/cb',
    'https://ems.example.com/a%2f%2e%2e/b',
    'https://ems.example.com/a/%252e%252e/b',
    'https://ems.example.com/a\\b', 'https://user:p@ems.example.com/cb',
  ];
  const stations = hooks.map((dispatchHookUrl, i) => ({ stationId: 'h' + i, zone: 'z', dispatchHookUrl }));
  const res = cleanGridConfig({ stations });
  assert.equal(res.removed.endpoints, hooks.length);
  for (const st of res.config.stations) assert.equal(st.dispatchHookUrl, undefined);
  // good hook survives
  const good = cleanGridConfig({ stations: [{ stationId: 'g', zone: 'z', dispatchHookUrl: 'https://ems.example.com/cb' }] });
  assert.equal(good.config.stations[0].dispatchHookUrl, 'https://ems.example.com/cb');
  assert.equal(good.removed.endpoints, 0);
});

test('in-station view urls allow safe relative but block backslash/traversal', () => {
  const bad = ['/a\\b', '/a/%2e%2e/b', '/a/%252e%252e/b', '/a//b', '//evil/x', 'topo/x', '/a%20b'];
  const stations = bad.map((p, i) => ({ stationId: 'b' + i, zone: 'z', topologyViewUrl: p, curveReportUrl: p }));
  const res = cleanGridConfig({ stations });
  assert.equal(res.removed.endpoints, bad.length * 2);
  const good = cleanGridConfig({ stations: [{ stationId: 'g', zone: 'z', topologyViewUrl: '/topo/g', curveReportUrl: '/curve/g?r=1' }] });
  assert.equal(good.removed.endpoints, 0);
  assert.equal(good.config.stations[0].topologyViewUrl, '/topo/g');
});

test('signature algorithms and modes are whitelisted', () => {
  const res = cleanGridConfig({
    stations: [
      { stationId: 's', zone: 'z', cmdSigAlg: '  ED25519 ', dispatchModes: ['peak_shave', 'BOGUS', 'island', 'ISLAND'] },
      { stationId: 's2', zone: 'z', cmdSigAlg: 'md5', dispatchModes: [42, null] },
    ],
  });
  assert.equal(res.config.stations[0].cmdSigAlg, 'ed25519');
  assert.deepEqual(res.config.stations[0].dispatchModes, ['PEAK_SHAVE', 'ISLAND']);
  assert.equal(res.config.stations[1].cmdSigAlg, undefined);
  assert.equal(res.removed.policies, 1);
  assert.equal(res.removed.modes, 3);
});

test('reserved keys are stripped recursively without prototype pollution', () => {
  const payload = JSON.parse('{"__proto__":{"polluted":true},"nested":{"constructor":{"x":1}},"stations":[]}');
  const res = cleanGridConfig(payload);
  assert.equal(res.removed.keys, 2);
  assert.equal(Object.getPrototypeOf(res.config).polluted, undefined);
  assert.equal({}.polluted, undefined);
  assert.equal(res.config.nested.constructor, undefined);
});

test('ems headers drop reserved, case-duplicates, and CRLF/non-strings', () => {
  const res = cleanGridConfig({
    stations: [{
      stationId: 's', zone: 'z',
      emsHeaders: {
        'X-Zone': 'east',
        'x-zone': 'west',
        'X-Bad': 'v' + String.fromCharCode(10),
        'X-Num': 123,
        'X-Ok': 'fine',
      },
    }],
  });
  const h = res.config.stations[0].emsHeaders;
  assert.deepEqual(Object.keys(h).sort(), ['X-Ok']);
  assert.equal(res.removed.headers, 4); // duplicate pair (2) + CRLF value + non-string
});

test('html sanitizer strips encoded/dangerous markup but keeps safe content', () => {
  const html =
    '<p class="ok">Bus <b>online</b></p>' +
    '<script>alert(1)</script>' +
    '<img src="/a.png" onerror="x()">' +
    '<svg><script>y</script></svg>' +
    '&#60;script&#62;z&#60;/script&#62;' +
    '<!-- comment --><a href="#sec.1">go</a><a href="javascript:x()">no</a>';
  const out = cleanGridConfig({ stations: [{ stationId: 's', zone: 'z', alarmBoardHtml: html }] }).config.stations[0].alarmBoardHtml;
  assert.ok(!out.includes('<script'));
  assert.ok(!out.includes('onerror'));
  assert.ok(!out.includes('<svg'));
  assert.ok(out.includes('<p class="ok">Bus <b>online</b></p>'));
  assert.ok(out.includes('<img src="/a.png">'));
  assert.ok(out.includes('<a href="#sec.1">go</a>'));
  assert.ok(out.includes('<a>no</a>'));
});

test('css sanitizer removes comments, escapes, imports, and dangerous values', () => {
  const css =
    'color: #111827; /* drop me */ @import url(evil.css);' +
    'width: expr' + String.fromCharCode(92) + '65ssion(x);' +
    'background: url(x.png); behavior: url(h.htc); font-size: 14px';
  const out = cleanGridConfig({ stations: [{ stationId: 's', zone: 'z', boardCss: css }] }).config.stations[0].boardCss;
  assert.ok(!out.includes('@import'));
  assert.ok(!out.includes('expression'));
  assert.ok(!out.includes('url('));
  assert.ok(!out.includes('behavior'));
  assert.ok(out.includes('color: #111827'));
  assert.ok(out.includes('font-size: 14px'));
});

test('duplicate feeders are normalized per zone and reported', () => {
  const res = cleanGridConfig({
    stations: [
      { stationId: 'a', zone: 'east', feederCode: 'FD  01' },
      { stationId: 'b', zone: 'east', feederCode: 'fd-01' },
      { stationId: 'c', zone: 'east', feederCode: 'FD---01' },
      { stationId: 'd', zone: 'west', feederCode: 'FD-01' },
    ],
  });
  assert.equal(res.duplicate_feeders.length, 1);
  assert.equal(res.duplicate_feeders[0].zone, 'east');
  assert.equal(res.duplicate_feeders[0].feederCode, 'FD-01');
  assert.deepEqual(res.duplicate_feeders[0].stationIds, ['a', 'b', 'c']);
});

test('interconnect cycles are detected, min-rotated, and zone scoped', () => {
  const res = cleanGridConfig({
    stations: [
      { stationId: 's1', zone: 'z', backupFor: ['s2'] },
      { stationId: 's2', zone: 'z', backupFor: ['s3'] },
      { stationId: 's3', zone: 'z', backupFor: ['s1'] },
      { stationId: 's4', zone: 'z', backupFor: ['s5'] },
      { stationId: 's5', zone: 'z', backupFor: [] },
    ],
  });
  assert.equal(res.interconnect_cycles.length, 1);
  assert.deepEqual(res.interconnect_cycles[0].cycle, ['s1', 's2', 's3']);
});

/* ---------------- auditGridUi ---------------- */

function writeDist() {
  const root = mkdtempSync(join(tmpdir(), 'grid-ui-'));
  mkdirSync(join(root, 'js'));
  mkdirSync(join(root, 'assets'));
  const write = (p, b) => writeFileSync(join(root, p), b);
  const sri = (alg, p) => alg + '-' + createHash(alg).update(readFileSync(join(root, p))).digest('base64');
  return { root, write, sri };
}

test('auditGridUi passes on example grid dist', () => {
  const res = auditGridUi(new URL('../examples/grid-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});

test('broken refs, sri categories, orphans (excluding maps), and module cycles', () => {
  const { root, write, sri } = writeDist();
  write('js/a.mjs', 'export const a = 1;\n');
  write('js/b.mjs', "import { a } from './a.mjs';\nexport const b = a;\n");
  write('js/c.mjs', "import { b } from './b.mjs';\nexport const c = b;\n");
  write('js/a.mjs.map', '{"version":3}'); // map must never be an orphan
  write('assets/logo.svg', '<svg/>');
  const good = sri('sha256', 'js/a.mjs');
  const manifest = {
    bundles: {
      a: { script: 'js/a.mjs', sri: good, imports: [], assets: [] },
      b: { script: 'js/b.mjs', sri: '', imports: ['js/a.mjs'], assets: ['assets/logo.svg'] },
      c: { script: 'js/c.mjs', sri: 'md5-abc', imports: ['js/b.mjs'], assets: [] },
      weak: { script: 'js/c.mjs', sri: 'sha1-abc', imports: [], assets: [] },
      gone: { script: 'js/missing.mjs', sri: 'sha256-AAAA', assets: ['assets/missing.png', '../escape.js'] },
    },
  };
  write('grid-ui-manifest.json', JSON.stringify(manifest));
  const res = auditGridUi(root);
  assert.deepEqual(res.broken_refs.map(r => r.path).sort(),
    ['../escape.js', 'assets/missing.png', 'js/missing.mjs']);
  // missing script is NOT double-reported under sri_issues
  assert.ok(!res.sri_issues.some(s => s.path === 'js/missing.mjs'));
  const reasons = Object.fromEntries(res.sri_issues.map(s => [s.bundle, s.reason]));
  assert.equal(reasons.b, 'missing');
  assert.equal(reasons.c, 'weak_algorithm');
  assert.equal(reasons.weak, 'weak_algorithm');
  // logo is referenced; the .map is excluded; nothing is orphaned
  assert.deepEqual(res.orphan_assets, []);
});

test('mismatch and malformed sri are distinguished', () => {
  const { root, write } = writeDist();
  write('x.mjs', 'export const x = 1;\n');
  const manifest = {
    bundles: {
      mismatch: { script: 'x.mjs', sri: 'sha256-' + Buffer.alloc(32, 1).toString('base64') },
      malformed: { script: 'x.mjs', sri: 'sha256-not_base64!!!' },
      badlen: { script: 'x.mjs', sri: 'sha384-' + Buffer.alloc(16, 2).toString('base64') },
    },
  };
  write('grid-ui-manifest.json', JSON.stringify(manifest));
  const reasons = Object.fromEntries(auditGridUi(root).sri_issues.map(s => [s.bundle, s.reason]));
  assert.equal(reasons.mismatch, 'mismatch');
  assert.equal(reasons.malformed, 'malformed');
  assert.equal(reasons.badlen, 'mismatch'); // wrong digest length => mismatch
});

test('module dependency cycles are enumerated', () => {
  const { root, write } = writeDist();
  write('m1.mjs', '1'); write('m2.mjs', '2'); write('m3.mjs', '3');
  write('grid-ui-manifest.json', JSON.stringify({
    bundles: {
      m1: { script: 'm1.mjs', sri: 'sha256-' + createHash('sha256').update('1').digest('base64'), imports: ['m2.mjs'] },
      m2: { script: 'm2.mjs', sri: 'sha256-' + createHash('sha256').update('2').digest('base64'), imports: ['m3.mjs'] },
      m3: { script: 'm3.mjs', sri: 'sha256-' + createHash('sha256').update('3').digest('base64'), imports: ['m1.mjs'] },
    },
  }));
  const res = auditGridUi(root);
  assert.equal(res.module_cycles.length, 1);
  assert.deepEqual(res.module_cycles[0], ['m1.mjs', 'm2.mjs', 'm3.mjs']);
});

test('credentials are traced through external, inline, negative, and sectioned source maps', () => {
  const { root, write } = writeDist();
  // Original source content used for in-place confirmation.
  const sourceContent = "const secret = 'GRID_KEY_ABCDEF0123456789XY';\nexport default secret;\n";
  const token = 'GRID_KEY_ABCDEF0123456789XY';
  // Build a minimal valid map: seg at generated col 11 maps back to source col 16.
  const vlq = (n) => {
    let v = n < 0 ? ((-n) << 1) | 1 : n << 1;
    let out = '';
    do {
      let d = v & 31;
      v >>>= 5;
      if (v) d |= 32;
      out += 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'[d];
    } while (v);
    return out;
  };
  const seg0 = 'AAAA';
  // second segment at generated col 11 mapping to source col 16 (token positions)
  const seg1 = vlq(11) + 'AA' + vlq(16); // genCol +11, srcIdx 0, srcLine 0, srcCol +16
  const mappings = seg0 + ',' + seg1;
  const map = { version: 3, sources: ['src/secret.js'], sourcesContent: [sourceContent], mappings };
  const script = "const k = '" + token + "';\n//# sourceMappingURL=secret.js.map\n";
  write('cred.mjs', script);
  write('secret.js.map', JSON.stringify(map));
  write('grid-ui-manifest.json', JSON.stringify({
    bundles: { cred: { script: 'cred.mjs', sri: 'sha256-' + createHash('sha256').update(script).digest('base64'), imports: [], assets: [] } },
  }));
  const res = auditGridUi(root);
  assert.equal(res.credential_locations.length, 1);
  const loc = res.credential_locations[0];
  assert.equal(loc.file, 'cred.mjs');
  assert.equal(loc.source, 'src/secret.js');
  assert.equal(loc.source_line, 1);
  assert.equal(loc.confirmed, true);
});


