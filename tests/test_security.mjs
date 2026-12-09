import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { cleanRollout, auditBundle } from '../otaguard.mjs';

const WORK_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const TMP_ROOT = fs.mkdtempSync(path.join(WORK_ROOT, '.tmp-otaguard-'));

const ZW = String.fromCharCode(0x200b);

test('prototype-pollution keys are stripped and counted', () => {
  const input = JSON.parse('{"__proto__":{"x":1},"ok":1,"n":{"constructor":2,"prototype":3}}');
  const r = cleanRollout(input);
  assert.equal(r.removed.keys, 3);
  assert.equal(Object.prototype.hasOwnProperty.call(r.config, '__proto__'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(r.config.n, 'constructor'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(r.config.n, 'prototype'), false);
  assert.equal(({}).x, undefined);
});

test('endpoint policy blocks internal and encoded traversal addresses', () => {
  const bad = [
    'http://127.0.0.1/', 'https://0x7f000001/', 'https://2130706433/',
    'https://10.0.0.1/', 'https://169.254.169.254/', 'https://[::1]/',
    'https://[::ffff:127.0.0.1]/', 'https://[64:ff9b::c0a8:1]/',
    'https://[2002:7f00:1::1]/', 'https://localhost/', 'https://foo.internal/',
    '//evil.com/x', '/a/../b', '/a/%252e%252e/b', `/a${ZW}b`, '/a//b',
    'https://user:p@example.com/', 'https://example.com/%2e%2e/etc',
  ];
  for (const u of bad) {
    const r = cleanRollout({ channels: [{ mirrorUrl: u }] });
    assert.equal(r.removed.addresses, 1, u);
    assert.equal(r.config.channels[0].mirrorUrl, undefined, u);
  }
  const good = [
    '/fw/v1.bin', '/a/b?x=1#h', 'https://ota.example.com/fw/v1',
    'https://8.8.8.8/', 'https://[2606:4700::1111]/', 'https://[::ffff:8.8.8.8]/',
  ];
  for (const u of good) {
    const r = cleanRollout({ channels: [{ telemetryUrl: u }] });
    assert.equal(r.removed.addresses, 0, u);
    assert.equal(r.config.channels[0].telemetryUrl, u);
  }
});

test('signature algorithms are normalized or rejected', () => {
  const r = cleanRollout({ channels: [{ signatureAlg: ' Ed25519 ' }, { signatureAlg: 'sha1' }] });
  assert.equal(r.config.channels[0].signatureAlg, 'ed25519');
  assert.equal(r.config.channels[1].signatureAlg, undefined);
  assert.equal(r.removed.policies, 1);
});

test('device headers reject case-duplicate smuggling and CRLF/NUL/non-string', () => {
  const r = cleanRollout({
    channels: [{
      deviceHeaders: {
        'X-Ok': 'yes', 'X-Foo': '1', 'x-foo': '2',
        ['X-Bad' + String.fromCharCode(13, 10) + 'X-Inject']: '1',
        'X-Nul': 'a' + String.fromCharCode(0) + 'b',
        'X-Num': 7,
      },
    }],
  });
  const h = r.config.channels[0].deviceHeaders;
  assert.equal(h['X-Ok'], 'yes');
  assert.equal(h['X-Foo'], undefined);
  assert.equal(h['x-foo'], undefined);
  assert.ok(r.removed.headers >= 5);
});

test('HTML sanitizer defeats nested entities, dangerous subtrees and attr injection', () => {
  assert.equal(
    cleanRollout({ channels: [{ releaseNotesHtml: '<p>Hi</p><script>alert(1)</script>' }] })
      .config.channels[0].releaseNotesHtml,
    '<p>Hi</p>',
  );
  const nested = cleanRollout({
    channels: [{ releaseNotesHtml: '&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;' }],
  }).config.channels[0].releaseNotesHtml;
  assert.equal(nested, '');
  const img = cleanRollout({
    channels: [{ warningBannerHtml: '&lt;img src=x onerror=alert(1)&gt;' }],
  }).config.channels[0].warningBannerHtml;
  assert.equal(img, '<img>');
  const link = cleanRollout({
    channels: [{ releaseNotesHtml: '<a href="java&#115;cript:alert(1)" onclick="x">go</a>' }],
  }).config.channels[0].releaseNotesHtml;
  assert.equal(link, '<a>go</a>');
  const safe = cleanRollout({
    channels: [{ releaseNotesHtml: '<a href="#sec-1" class="c">x</a><img src="/img/a.png" alt="a">' }],
  }).config.channels[0].releaseNotesHtml;
  assert.ok(safe.includes('href="#sec-1"'));
  assert.ok(safe.includes('src="/img/a.png"'));
  assert.ok(!safe.includes('onclick'));
});

test('CSS sanitizer decodes escapes and keeps only allowlisted declarations', () => {
  const r = cleanRollout({
    channels: [{ bannerCss: 'c\\6flor: red; behavior: url(x.htc); font-size: 14px; background-color: \\75 rl(javascript:x)' }],
  }).config.channels[0].bannerCss;
  assert.equal(r, 'color: red; font-size: 14px');
});

test('fleet duplicate builds and canonical rollout cycles', () => {
  const r = cleanRollout({
    channels: [
      { id: 'a1', fleet: 'f', releases: [{ buildTag: 'GW 2.4.0' }], requires: ['a2'] },
      { id: 'a2', fleet: 'f', releases: [{ buildTag: 'gw--2.4.0' }], requires: ['a1'] },
      { id: 'self', fleet: 'f', requires: ['self'] },
    ],
  });
  assert.deepEqual(r.duplicate_builds, [
    { fleet: 'f', buildTag: 'gw-2.4.0', channels: ['a1', 'a2'] },
  ]);
  assert.deepEqual(r.rollout_cycles, [
    { fleet: 'f', cycle: ['a1', 'a2', 'a1'] },
    { fleet: 'f', cycle: ['self', 'self'] },
  ]);
});

/* ---------------- audit bundle + sourcemap ---------------- */
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function vlq(v) {
  let x = (Math.abs(v) << 1) | (v < 0 ? 1 : 0);
  let out = '';
  do {
    let d = x & 31;
    x >>>= 5;
    if (x > 0) d |= 32;
    out += B64[d];
  } while (x > 0);
  return out;
}

test('audit: recursive orphans, SRI reasons, cycles and sourcemap credentials', () => {
  const dir = TMP_ROOT;
  try {
    const secret = 'OTA_SECRET_ABCDEFGHIJKLMNOP';
    const app = "export const boot = 1;\n";
    const scriptLines = ['// gen', `const T = "${secret}";`];
    const secretCol = scriptLines[1].indexOf(secret);
    const map = {
      version: 3,
      sources: ['src/secret.ts'],
      sourcesContent: [secret + '\n'],
      mappings: ['', [vlq(secretCol), vlq(0), vlq(0), vlq(0)].join('')].join(';'),
    };
    const script = scriptLines.join('\n') + '\n//# sourceMappingURL=data:application/json;base64,'
      + Buffer.from(JSON.stringify(map)).toString('base64') + '\n';
    const appHash = crypto.createHash('sha256').update(app).digest('base64');
    const scriptHash = crypto.createHash('sha256').update(script).digest('base64');
    fs.mkdirSync(path.join(dir, 'js'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'assets'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'app.mjs'), app);
    fs.writeFileSync(path.join(dir, 'js', 'secret.js'), script);
    fs.writeFileSync(path.join(dir, 'js', 'weak.js'), 'weak');
    fs.writeFileSync(path.join(dir, 'assets', 'a.css'), 'x');
    fs.writeFileSync(path.join(dir, 'js', 'orphan.js'), '// orphan subdir');
    fs.writeFileSync(path.join(dir, 'root.map'), '{}');
    const manifest = {
      chunks: {
        main: { file: 'app.mjs', integrity: `sha256-${appHash}`, imports: ['cyc1'] },
        secret: { file: 'js/secret.js', integrity: `sha256-${scriptHash}` },
        weak: { file: 'js/weak.js', integrity: 'sha1-deadbeef' },
        missing: { file: 'js/nope.js' },
        escape: { file: '../outside.txt' },
        asset: { assets: ['assets/a.css', 'assets/missing.png'] },
        cyc1: { imports: ['cyc2'] },
        cyc2: { imports: ['cyc1'] },
      },
    };
    fs.writeFileSync(path.join(dir, 'ota-console-manifest.json'), JSON.stringify(manifest));

    const r = auditBundle(dir);
    assert.deepEqual(r.broken_refs, [
      { chunk: 'missing', path: 'js/nope.js' },
      { chunk: 'escape', path: '../outside.txt' },
      { chunk: 'asset', path: 'assets/missing.png' },
    ]);
    const reasons = Object.fromEntries(r.sri_issues.map((i) => [i.chunk, i.reason]));
    assert.equal(reasons.weak, 'weak_algorithm');
    assert.equal(reasons.missing, undefined); // missing file must not produce SRI issue
    assert.deepEqual(r.orphan_assets, ['js/orphan.js']); // root.map excluded
    assert.deepEqual(r.module_cycles, [['cyc1', 'cyc2', 'cyc1']]);
    assert.equal(r.credential_locations.length, 1);
    const loc = r.credential_locations[0];
    assert.equal(loc.file, 'js/secret.js');
    assert.equal(loc.line, 2);
    assert.equal(loc.column, secretCol + 1);
    assert.equal(loc.source, 'src/secret.ts');
    assert.equal(loc.source_line, 1);
    assert.equal(loc.source_column, 1);
    assert.equal(loc.confirmed, true);
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* best-effort cleanup */ }
  }
});
