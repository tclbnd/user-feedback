import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { clean, audit } from '../searchshield.mjs';

function scratchRoot(prefix) {
  const candidates = [process.env.TMPDIR, tmpdir(), process.cwd(), join(process.cwd(), '.scratch')]
    .filter((value, index, all) => value && all.indexOf(value) === index);
  for (const base of candidates) {
    let dir = null;
    try { dir = mkdtempSync(join(base, prefix)); } catch (error) { void error; }
    if (dir == null) continue;
    try {
      const probe = join(dir, 'probe');
      writeFileSync(probe, 'ok');
      if (readFileSync(probe, 'utf8') === 'ok') { rmSync(probe, { force: true }); return dir; }
    } catch (error) { void error; }
    try { rmSync(dir, { recursive: true, force: true }); } catch (error) { void error; }
  }
  throw new Error('no writable scratch directory');
}

test('basic site search input', () => {
  const input = JSON.parse(readFileSync(new URL('../examples/search.json', import.meta.url), 'utf8'));
  const output = clean(input);
  assert.equal(output.suggest, '/suggest?q=travel');
  assert.equal(output.pins[0].url, '/handbook/travel');
  assert.equal(output.highlight, 'Read <mark>travel</mark> details');
  assert.deepEqual(output.errors, []);
});

test('basic release inventory', () => {
  const output = audit('examples/release');
  assert.deepEqual(output.missing, []);
  assert.deepEqual(output.orphans, ['old.css']);
  assert.deepEqual(output.mapErrors, []);
  assert.equal(output.tokens.length, 1);
  assert.deepEqual(output.tokens[0], {
    file: 'search.js', line: 1, column: 22,
    original: { file: 'src/travel.ts', line: 5, column: 5 },
  });
});

test('unbalanced highlight tags close at end', () => {
  const output = clean({ highlight: '<b>one<em>two' });
  assert.equal(output.highlight, '<b>one<em>two</em></b>');
});

test('banned containers drop content, comments removed', () => {
  const output = clean({ highlight: 'a<!--x--!>b<script>kill</script>c<style>z</style>d' });
  assert.equal(output.highlight, 'abcd');
});

test('only lowercase allowed highlight tags survive', () => {
  const output = clean({ highlight: '<mark class="x">hit</mark><i>skip</i><MARK>upper</MARK>' });
  assert.equal(output.highlight, '<mark>hit</mark>skipupper');
});

test('simple cycles deduplicate and start at smallest node', () => {
  const output = clean({ aliases: { b: 'a' }, synonyms: { a: ['b'] } });
  assert.deepEqual(output.cycles, [['a', 'b', 'a']]);
  assert.deepEqual(output.aliases, {});
  assert.deepEqual(output.synonyms, {});
});

test('reserved keys rejected', () => {
  const output = clean({ aliases: { ['__proto__']: 'x' }, synonyms: { ok: ['constructor'] } });
  assert.equal(Object.prototype.hasOwnProperty.call(output.aliases, '__proto__'), false);
  assert.deepEqual(output.errors.map(e => e.reason), ['reserved-key', 'reserved-key']);
});

test('rejects unsafe and special hosts while keeping text form', () => {
  const good = ['/a?b=1#c', 'https://site.example.com/x', 'https://EXAMPLE.com:8443/p'];
  const bad = [
    '//evil.example.com/x', 'https://localhost/x', 'https://10.0.0.5/x',
    'https://user@host.example.com/x', 'https://host.example.com/../x',
    'https://host.example.com/%2e%2e/x', 'https://host.example.com/a%5cb',
    'https://[::1]/x', 'https://169.254.1.1/x', 'https://192.168.0.1/x',
    'https://172.20.0.1/x', 'https://0.0.0.0/x', 'https://1.2.3.4:99999/x',
    'https://single/x', 'https://127.0.0.1/x', 'https://[::ffff:10.0.0.1]/x',
  ];
  const pins = [...good.slice(1).map(url => ({ url })), ...bad.map(url => ({ url }))];
  const output = clean({ suggest: good[0], pins });
  assert.deepEqual(output.pins.map(pin => pin.url), good.slice(1));
  assert.ok(output.errors.every(error => error.reason === 'unsafe-url'));
});

test('wildcards enforce length and character limits', () => {
  const output = clean({
    wildcards: ['travel-??', '**bad', 'a***b', '*'.repeat(2), '?'.repeat(9), 'z'.repeat(97), 'bad/slash', 42],
  });
  assert.deepEqual(output.wildcards, ['travel-??']);
  const reasons = output.errors.map(error => error.reason);
  assert.deepEqual(reasons, Array(6).fill('unsafe-wildcard').concat('invalid-term'));
});

test('highlight closes nested pairs to the nearest match', () => {
  const output = clean({ highlight: '<b>a<em>b</b>c' });
  assert.equal(output.highlight, '<b>a<em>b</em></b>c');
});

test('entities stay as literal text and unknown tags are stripped', () => {
  const output = clean({ highlight: 'a &amp; b <span>c</span><br/>d' });
  assert.equal(output.highlight, 'a &amp; b cd');
});

test('release audit finds path problems, cycles, integrity and tokens', () => {
  const root = scratchRoot('searchshield-test-');
  try {
    mkdirSync(join(root, 'dist', 'chunks'), { recursive: true });
    mkdirSync(join(root, 'dist', 'maps'), { recursive: true });
    const inner = JSON.stringify({ version: 3, sources: ['x.ts'], mappings: 'AAAA' });
    const entry = 'export const t = "SEARCH_DEMO_ONE000000001";\n//# sourceMappingURL=maps/entry.map\n';
    writeFileSync(join(root, 'dist', 'entry.js'), entry);
    writeFileSync(join(root, 'dist', 'chunks', 'topic.js'), 'SEARCH_DEMO_TWO000000002\n//# sourceMappingURL=../maps/lost.map\n');
    writeFileSync(join(root, 'dist', 'chunks', 'style.css'), '.x{content:"SEARCH_DEMO_THREE0000003"}\n');
    writeFileSync(join(root, 'dist', 'maps', 'entry.map'), inner);
    writeFileSync(join(root, 'dist', 'stale.js'), 'old\n');
    const digest = 'sha256-' + createHash('sha256').update(entry).digest('base64');
    writeFileSync(join(root, 'release.json'), JSON.stringify({
      modules: {
        alpha: {
          entry: 'entry.js', dictionary: 'topics.dat', chunks: ['chunks/topic.js'],
          critical: ['chunks/style.css'], deps: ['beta', 'nowhere'],
        },
        beta: { entry: 'chunks/style.css', dictionary: 'terms.dat', deps: ['alpha'] },
      },
      integrity: { 'entry.js': digest, 'chunks/style.css': 'md5-abc', 'stale.js': 'sha256-abc' },
    }));
    const output = audit(root);
    assert.deepEqual(output.orphans, ['stale.js']);
    assert.deepEqual(output.missing, [
      { module: 'alpha', kind: 'dictionary', file: 'topics.dat' },
      { module: 'beta', kind: 'dictionary', file: 'terms.dat' },
    ]);
    assert.deepEqual(output.missingDeps, [{ module: 'alpha', dependency: 'nowhere' }]);
    assert.deepEqual(output.cycles, [['alpha', 'beta', 'alpha']]);
    assert.deepEqual(output.integrity, [
      { file: 'chunks/style.css', status: 'invalid' },
      { file: 'stale.js', status: 'mismatch' },
    ]);
    assert.deepEqual(output.tokens, [
      { file: 'chunks/style.css', line: 1, column: 13, original: null },
      { file: 'chunks/topic.js', line: 1, column: 1, original: null },
      { file: 'entry.js', line: 1, column: 19, original: { file: 'dist/maps/x.ts', line: 1, column: 1 } },
    ]);
    assert.deepEqual(output.mapErrors, ['chunks/topic.js']);
  } finally {
    try { rmSync(root, { recursive: true, force: true }); } catch (error) { void error; }
  }
});
