import assert from 'node:assert/strict';
import { test, after } from 'node:test';
import { mkdtempSync, mkdirSync, writeFileSync, symlinkSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import { cleanCourseware, auditBundle } from '../courseguard.mjs';

const REPO_ROOT = fileURLToPath(new URL('../', import.meta.url));
const TMP_ROOT = join(REPO_ROOT, '.test-tmp');
mkdirSync(TMP_ROOT, { recursive: true });
after(() => rmSync(TMP_ROOT, { recursive: true, force: true }));

const clean = (cfg) => cleanCourseware(cfg);
const addrVerdict = (u) => {
  const r = clean({ units: [{ id: 'u', course: 'c', launchUrl: u }] });
  return { kept: r.config.units[0].launchUrl, removed: r.removed.addresses };
};

test('addresses: every bypass family is rejected and counted', () => {
  const attacks = [
    'https://@evil.com/', 'https://user:@evil.com/', 'https://u:p@evil.com/', 'https://%40evil.com/',
    'https://0x7f000001/', 'https://0xc0a80001/', 'https://0x0a000001/', 'https://0xac100001/',
    'https://0x7f.0.0.1/', 'https://127.0.0.1/', 'https://10.1.2.3/', 'https://192.168.0.1/',
    'https://172.16.0.1/', 'https://100.64.0.1/', 'https://169.254.169.254/',
    'https://[::1]/', 'https://[::ffff:127.0.0.1]/', 'https://[::ffff:10.0.0.1]/',
    'https://[64:ff9b::10.0.0.1]/', 'https://[2002:c0a8:101::]/', 'https://[2001:0::1]/',
    'https://[2001:2::1]/', 'https://[2001:db8::1]/', 'https://[fc00::1]/', 'https://[ff02::1]/', 'https://[fe80::1]/',
    'https://localhost/', 'https://localhost./', 'https://tool.local/', 'https://cb.internal/',
    'https://x.corp/', 'https://x.lan/', 'https://x.home/', 'https://x.intranet/',
    'https://x.invalid/', 'https://x.onion/', 'https://x.test/', 'https://x.example/', 'https://a.b.example/',
    '/a/%252e%252e/%252e%252e/etc', '/x/%2e%2e/secret', '/x/%5c..%5cwin', '/a/%2f%2fb', '/a//b',
    '/a\\b', 'http://example.com/', 'https://evil.com/%2e%2e/x',
  ];
  for (const u of attacks) {
    const v = addrVerdict(u);
    assert.equal(v.kept, undefined, `should drop ${u}`);
    assert.equal(v.removed, 1, `count for ${u}`);
  }
});

test('addresses: in-site paths and public https are preserved', () => {
  for (const u of ['/lti/u1', '/media/a-b_c.mp4', '/', 'https://example.com/path?q=1', 'https://cdn.example.org:8443/m.mp4', 'https://[2606:4700::1]/']) {
    const v = addrVerdict(u);
    assert.equal(v.kept, u, `should keep ${u}`);
    assert.equal(v.removed, 0);
  }
});

test('prototype reserved keys are stripped at every depth with counts', () => {
  const r = clean(JSON.parse('{"a":{"__proto__":{"x":1}},"b":{"constructor":{"y":2},"prototype":{"z":3}},"c":4}'));
  assert.equal(r.removed.keys, 3);
  assert.deepEqual(r.config, { a: {}, b: {}, c: 4 });
  assert.equal(({}).polluted, undefined);
});

test('ltiHeaders case-fold dedup removes every copy of repeated names', () => {
  const r = clean({ ltiHeaders: { 'X-Cb': 'a', 'x-cb': 'b', 'X-Other': 'c', 'X-CB': 'd' } });
  assert.equal(r.removed.headers, 3);
  assert.deepEqual(r.config.ltiHeaders, { 'X-Other': 'c' });
});

test('digestAlg converges to strong normalized algorithms', () => {
  assert.equal(clean({ digestAlg: ' SHA256 ' }).config.digestAlg, 'sha256');
  const r = clean({ weak: { digestAlg: 'sha1' }, strong: { digestAlg: 'sha384' } });
  assert.equal(r.removed.policies, 1);
  assert.equal(r.config.weak.digestAlg, undefined);
  assert.equal(r.config.strong.digestAlg, 'sha384');
});

test('rich text strips comments/PI/declarations and forbidden subtrees', () => {
  assert.equal(clean({ lessonHtml: '<!-- x --!><p>ok</p><?p?><!D>' }).config.lessonHtml, '<p>ok</p>');
  const nested = clean({ lessonHtml: '<div><svg><script>alert(1)</script></svg><p>keep</p></div>' });
  assert.match(nested.config.lessonHtml, /<p>keep<\/p>/);
  assert.doesNotMatch(nested.config.lessonHtml, /script|svg|alert/i);
  const raw = clean({ lessonHtml: '<p>a</p><style>x{}</style><title>t</title><p>b</p>' });
  assert.equal(raw.config.lessonHtml, '<p>a</p><p>b</p>');
});

test('rich text neutralizes entity-encoded dangerous links and keeps safe anchors', () => {
  const bad = clean({ lessonHtml: '<a href="&amp;#106;avascript:alert(1)">x</a>' });
  assert.doesNotMatch(bad.config.lessonHtml, /javascript/i);
  assert.equal(bad.config.lessonHtml, '<a>x</a>');
  const good = clean({ lessonHtml: '<a href="#section-1">跳</a><a href="/lti/1">L</a><img src="/a.png" alt="x"><b>导学</b>' });
  assert.equal(good.config.lessonHtml, '<a href="#section-1">跳</a><a href="/lti/1">L</a><img src="/a.png" alt="x"><b>导学</b>');
  const dup = clean({ lessonHtml: '<a href="/a" HREF="/b" title="t">x</a><img src="javascript:1" alt="ok">' });
  assert.equal(dup.config.lessonHtml, '<a title="t">x</a><img alt="ok">');
});

test('caption style decodes escapes, strips comments, dedupes by last value with first order', () => {
  assert.equal(clean({ captionStyle: 'color:navy' }).config.captionStyle, 'color:navy;');
  const dec = clean({ captionStyle: 'color:red; /* c */ background-color:\\23 f00; \\63 olor: blue;' });
  assert.equal(dec.config.captionStyle, 'color:blue;background-color:#f00;');
  const bad = clean({ captionStyle: 'color:red; background-color:expression(x); evil:1; opacity:1.2; text-align:center;' });
  assert.equal(bad.config.captionStyle, 'color:red;text-align:center;');
});

test('duplicate activity codes normalize and group by course', () => {
  const r = clean({ units: [
    { id: 'u1', course: 'c1', activities: [{ code: 'CS-1' }] },
    { id: 'u2', course: 'c1', activities: [{ code: 'cs 1' }] },
    { id: 'u3', course: 'c2', activities: [{ code: 'CS-1' }] },
  ] });
  assert.deepEqual(r.duplicate_codes, [{ course: 'c1', code: 'CS-1', units: ['u1', 'u2'] }]);
});

test('prerequisite cycles are canonical closed simple cycles', () => {
  const r = clean({ units: [
    { id: 'u1', course: 'c', prereqs: ['u2'] },
    { id: 'u2', course: 'c', prereqs: ['u1'] },
    { id: 'u3', course: 'c', prereqs: ['u3'] },
    { id: 'a', course: 'd', prereqs: ['b'] },
    { id: 'b', course: 'd', prereqs: ['c'] },
    { id: 'c', course: 'd', prereqs: ['a'] },
  ] });
  assert.deepEqual(r.prereq_cycles, [['a', 'b', 'c', 'a'], ['u1', 'u2', 'u1'], ['u3', 'u3']]);
});

function makeBundle() {
  const root = mkdtempSync(join(TMP_ROOT, 'bundle-'));
  const w = (rel, content) => { const p = join(root, rel); mkdirSync(join(p, '..'), { recursive: true }); writeFileSync(p, content); };
  const player = '<h1>Courseware</h1>\n';
  const quiz = 'export const ready = true;\n';
  w('pages/player.html', player);
  w('chunks/quiz.mjs', quiz);
  w('media/note.txt', 'ok\n');
  w('pages/noint.html', '<p>x</p>');
  w('chunks/weak.js', 'console.log(1);\n');
  w('chunks/tamper.js', 'real\n');
  w('sub/deep/orphan.js', 'orphan\n');
  w('stray.txt', 'stray\n');
  w('X.MAP', '{}');
  symlinkSync(join(root, 'media/note.txt'), join(root, 'link.js'));
  const manifest = {
    entries: {
      player: { file: 'pages/player.html', integrity: 'sha384-' + createHash('sha384').update(player).digest('base64'), imports: ['quiz'] },
      noint: { file: 'pages/noint.html' },
      weak: { file: 'chunks/weak.js', integrity: 'sha1-2jmj7l5rSw0yVb/vlWAYkK/YBwk=' },
      tampered: { file: 'chunks/tamper.js', integrity: 'sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=' },
      ghostfile: { file: 'pages/missing.html' },
    },
    modules: {
      quiz: { file: 'chunks/quiz.mjs', integrity: 'sha384-' + createHash('sha384').update(quiz).digest('base64'), imports: [] },
      cycA: { file: 'chunks/a.js', imports: ['cycB'] },
      cycB: { file: 'chunks/b.js', imports: ['cycA'] },
      cred: { file: 'chunks/cred.js', imports: [] },
    },
    lessons: {
      w1: { entry: 'player', widgets: { q: 'quiz', gw: 'nope' }, assets: ['media/note.txt'] },
      w2: { entry: 'ghost', assets: ['../outside.js', '/etc/passwd', 'missing.bin', 'link.js'] },
    },
  };
  w('chunks/a.js', 'export const a=1;\n');
  w('chunks/b.js', 'export const b=1;\n');
  const cred = 'COURSE_DEMO_ABCDEFGHIJKLMNOPQRST';
  w('chunks/cred.js', `const t="${cred}";\n//# sourceMappingURL=cred.js.map\n`);
  w('chunks/cred.js.map', JSON.stringify({ version: 3, sources: ['../src/cred.ts'], sourcesContent: [`const t="${cred}";\n`], mappings: 'AAAA' }));
  w('course-bundle.json', JSON.stringify(manifest));
  return root;
}

test('audit: orphans, broken refs, sri classes, module cycles, credentials', () => {
  const a = auditBundle(makeBundle());
  assert.equal(a.ok, true);
  assert.deepEqual(a.orphan_assets, ['stray.txt', 'sub/deep/orphan.js']);
  for (const s of ['invalid_path:../outside.js', 'invalid_path:/etc/passwd', 'invalid_path:link.js',
    'missing_file:missing.bin', 'missing_file:pages/missing.html', 'unknown_entry:ghost', 'unknown_module:nope']) {
    assert.ok(a.broken_refs.includes(s), `missing ${s} in ${JSON.stringify(a.broken_refs)}`);
  }
  assert.deepEqual(a.broken_refs, [...a.broken_refs].sort());
  assert.ok(a.sri_issues.includes('missing:pages/noint.html'));
  assert.ok(a.sri_issues.includes('weak:chunks/weak.js'));
  assert.ok(a.sri_issues.includes('mismatch:chunks/tamper.js'));
  assert.ok(!a.sri_issues.some((x) => x.includes('player.html') || x.includes('quiz.mjs')));
  assert.deepEqual(a.module_cycles, [['cycA', 'cycB', 'cycA']]);
  assert.equal(a.credential_locations.length, 1);
  assert.equal(a.credential_locations[0].credential, 'COURSE_DEMO_ABCDEFGHIJKLMNOPQRST');
  assert.equal(a.credential_locations[0].source, '../src/cred.ts');
  assert.equal(a.credential_locations[0].confirmed, true);
});
