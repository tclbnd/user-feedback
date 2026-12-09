import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { audit, clean } from '../apishield.mjs';

const example = name => new URL(`../examples/${name}`, import.meta.url);
const read = name => JSON.parse(fs.readFileSync(example(name), 'utf8'));

test('shows a valid example request', () => {
  const result = clean(read('console.json')).operations[0];
  assert.equal(result.endpoint, 'https://api.sample-console.net/v2/health');
  assert.equal(result.headers['x-example-format'], 'compact');
  assert.equal(result.preview, '当前接口可用');
});

test('finds a missing console entry', () => {
  const manifest = read('manifest.json');
  manifest.entries.help = 'help.js';
  const result = audit(fileURLToPath(example('release')), manifest);
  assert.deepEqual(result.missing, [{ kind: 'entry', owner: 'help', file: 'help.js' }]);
  assert.deepEqual(result.orphan, []);
});

const baseOperation = {
  id: 'op',
  origins: ['https://api.allowed.test'],
  callbackOrigins: ['https://cb.allowed.test'],
  allowedHeaders: ['X-Ok', 'X-Token'],
};

test('clean only keeps addresses authorized for the current operation', () => {
  const result = clean({
    operations: [
      {
        ...baseOperation,
        id: 'first',
        endpoint: 'https://api.allowed.test/v1/ping',
        callback: 'https://cb.allowed.test/hook',
      },
      {
        ...baseOperation,
        id: 'second',
        origins: ['https://other.allowed.test'],
        callbackOrigins: [],
        endpoint: 'https://api.allowed.test/v1/ping',
        callback: 'https://cb.allowed.test/hook',
      },
    ],
  });
  assert.equal(result.operations[0].endpoint, 'https://api.allowed.test/v1/ping');
  assert.equal(result.operations[0].callback, 'https://cb.allowed.test/hook');
  assert.equal(result.operations[1].endpoint, null);
  assert.equal(result.operations[1].callback, null);
});

test('clean never shares authorization across endpoint and callback fields', () => {
  const result = clean({
    operations: [
      {
        id: 'endpoint-only',
        origins: ['https://api.allowed.test'],
        callbackOrigins: [],
        endpoint: 'https://api.allowed.test/ping',
        callback: 'https://api.allowed.test/hook',
      },
      {
        id: 'callback-only',
        origins: [],
        callbackOrigins: ['https://cb.allowed.test'],
        endpoint: 'https://cb.allowed.test/ping',
        callback: 'https://cb.allowed.test/hook',
      },
    ],
  });
  assert.equal(result.operations[0].endpoint, 'https://api.allowed.test/ping');
  assert.equal(result.operations[0].callback, null);
  assert.equal(result.operations[1].endpoint, null);
  assert.equal(result.operations[1].callback, 'https://cb.allowed.test/hook');
});

test('clean rejects suspicious addresses and reused authorization', () => {
  const op = {
    ...baseOperation,
    endpoint: 'http://api.allowed.test/insecure',
    callback: '//cb.allowed.test/hook',
  };
  const result = clean({ operations: [op] }).operations[0];
  assert.equal(result.endpoint, null);
  assert.equal(result.callback, null);

  const rejected = clean({
    operations: [{
      ...baseOperation,
      endpoint: 'https://user:pass@api.allowed.test/x',
      callback: 'https://192.168.1.1/admin',
    }],
  }).operations[0];
  assert.equal(rejected.endpoint, null);
  assert.equal(rejected.callback, null);

  const paths = clean({
    operations: [{
      ...baseOperation,
      endpoint: 'https://api.allowed.test/a/../etc',
      callback: 'https://cb.allowed.test/a/%2e%2e/secret',
    }],
  }).operations[0];
  assert.equal(paths.endpoint, null);
  assert.equal(paths.callback, null);
});

test('clean enforces header allow list, casing and forbidden names', () => {
  const result = clean({
    operations: [{
      ...baseOperation,
      headers: {
        'X-OK': 'first',
        'x-ok': 'second',
        'X-Token': 'token',
        Host: 'api.allowed.test',
        'X-Forwarded-For': '127.0.0.1',
        'Proxy-Authorization': 'bearer x',
        'X-Not-Allowed': 'drop',
        'X-Bad-Value': 'line\nbreak',
      },
    }],
  }).operations[0].headers;
  assert.deepEqual(Object.keys(result), ['x-ok', 'x-token']);
  assert.equal(result['x-ok'], 'first');
  assert.equal(result['x-token'], 'token');
});

test('clean strips dangerous html but keeps text, layout and safe links', () => {
  const preview = [
    '<p>Hello <strong>world</strong></p>',
    '<!-- secret --!>',
    '<?pi target?>',
    '<!doctype html>',
    '<script>alert(1)<em>kept?</em></script>',
    '<style>.x{}</style>',
    '<form><input name="x"></form>',
    '<iframe src="https://evil.example"></iframe>',
    '<img src="x.png" alt="media">',
    '<custom-tag>plain words</custom-tag>',
    '<a href="https://api.allowed.test/docs" title="docs">Docs</a>',
    '<a href="javascript:alert(1)">bad</a>',
    '<a href="/docs#section">internal</a>',
    '<a href="//evil.test/path">proto-rel</a>',
    '</span>',
  ].join('');
  const out = clean({ operations: [{ id: 'rich', preview }] }).operations[0].preview;
  assert.ok(out.includes('<p>Hello <strong>world</strong></p>'));
  assert.ok(!out.includes('secret'));
  assert.ok(!out.includes('alert'));
  assert.ok(!out.includes('<script'));
  assert.ok(!out.includes('<iframe'));
  assert.ok(!out.includes('<img'));
  assert.ok(out.includes('plain words'));
  assert.ok(out.includes('href="https://api.allowed.test/docs"'));
  assert.ok(out.includes('href="/docs#section"'));
  assert.ok(!out.includes('javascript:'));
  assert.ok(!out.includes('//evil.test'));
  assert.ok(!out.includes('</span>'));
  assert.doesNotMatch(out, /^<\/[a-z]+>/);
});

test('clean classifies links after decoding nested entities', () => {
  const preview = [
    '<a href="&#106;avascript:alert(1)">blocked</a>',
    '<a href="https:&#47;&#47;api.allowed.test/a">numeric</a>',
    '<a href="https:&amp;#47;&amp;#47;api.allowed.test/b">nested</a>',
    '<a href="/safe#x">anchor</a>',
  ].join('');
  const out = clean({ operations: [{ id: 'ent', preview }] }).operations[0].preview;
  const anchors = out.match(/<a[^>]*>/g);
  assert.equal(anchors.length, 4);
  assert.ok(!anchors[0].includes('href'));
  assert.ok(anchors[1].includes('href="https:&#47;&#47;api.allowed.test/a"'));
  assert.ok(anchors[2].includes('href="https:&amp;#47;&amp;#47;api.allowed.test/b"'));
  assert.ok(anchors[3].includes('href="/safe#x"'));
});

test('clean drops disabled containers with void children without swallowing siblings', () => {
  const out = clean({
    operations: [{
      id: 'sib',
      preview: '<form><input name="x"><button>go</button></form><p>survived</p>',
    }],
  }).operations[0].preview;
  assert.equal(out, '<p>survived</p>');
});

test('clean removes prototype pollution keys at every level', () => {
  const result = clean({
    operations: [{
      id: 'proto',
      meta: {
        keep: 1,
        __proto__: { polluted: true },
        nested: { constructor: 'x', safe: 'y' },
        list: [{ prototype: 'drop', ok: 1 }],
      },
      errors: {
        E1: '<b>bold</b><script>x</script>',
      },
    }],
    meta: { prototype: 'drop', title: 'keep' },
  });
  assert.deepEqual(result.meta, { title: 'keep' });
  assert.deepEqual(result.operations[0].meta,
    { keep: 1, nested: { safe: 'y' }, list: [{ ok: 1 }] });
  assert.equal(result.operations[0].errors.E1, '<b>bold</b>');
});

test('clean returns fixed operation shape with empty defaults', () => {
  const result = clean({ operations: [{ id: 'shape' }] }).operations[0];
  assert.deepEqual(Object.keys(result),
    ['id', 'endpoint', 'callback', 'headers', 'preview', 'errors', 'meta']);
  assert.equal(result.endpoint, null);
  assert.equal(result.callback, null);
  assert.deepEqual(result.headers, {});
  assert.equal(result.preview, '');
  assert.deepEqual(result.errors, {});
  assert.deepEqual(result.meta, {});
});

function writeTree(root, tree) {
  for (const [relative, content] of Object.entries(tree)) {
    const absolute = path.join(root, relative);
    fs.mkdirSync(path.dirname(absolute), { recursive: true });
    fs.writeFileSync(absolute, content);
  }
}

test('audit reports orphans, missing references and integrity problems', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    const startJs = 'const marker = "APISHIELD_DEMO_ABCDEF123456";\n';
    const goodDigest = 'sha256-' + crypto
      .createHash('sha256').update(startJs).digest('base64');
    writeTree(root, {
      'start.js': startJs,
      'locales/en.js': 'export const en = 1;\n',
      'vendor/util.js': 'export const util = 1;\n',
      'vendor/app.js': 'import "./util.js";\n',
      'notes.txt': 'unreferenced\n',
      'unused.js': 'export const unused = 1;\n',
      'start.js.map': JSON.stringify({ version: 3 }),
    });

    const result = audit(root, {
      entries: { console: 'start.js', broken: 'missing.js' },
      locales: { en: ['locales/en.js'], fr: ['locales/fr.js'] },
      assets: ['notes.txt', 'bad/../escape.js'],
      modules: {
        'vendor/app.js': ['vendor/util.js', 'vendor/gone.js'],
        'vendor/util.js': ['vendor/app.js'],
      },
      integrity: {
        'start.js': goodDigest,
        'unused.js': 'sha256-AAAA',
      },
    });

    assert.deepEqual(result.orphan, ['unused.js']);
    assert.deepEqual(result.missing, [
      { kind: 'asset', owner: null, file: 'bad/../escape.js' },
      { kind: 'dependency', owner: 'vendor/app.js', file: 'vendor/gone.js' },
      { kind: 'entry', owner: 'broken', file: 'missing.js' },
      { kind: 'locale', owner: 'fr', file: 'locales/fr.js' },
    ]);
    assert.deepEqual(result.integrity, [
      { file: 'unused.js', reason: 'invalid' },
    ]);
    assert.deepEqual(result.cycles, [
      ['vendor/app.js', 'vendor/util.js', 'vendor/app.js'],
    ]);
    assert.equal(result.locations.length, 1);
    assert.deepEqual(result.locations[0], {
      file: 'start.js',
      line: 1,
      column: 17,
      original: null,
    });
    assert.deepEqual(result.mapErrors, []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('audit maps demo markers through an inline source map', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    const map = {
      version: 3,
      sources: ['src/start.ts'],
      // generated line 2 segment: gen col 0 -> src 0, original line delta +1
      // (1-based original line 2), original 0-based col 7 (1-based 8)
      mappings: ';AACO',
      sourceRoot: '',
    };
    const inline = 'data:application/json;charset=utf-8;base64,'
      + Buffer.from(JSON.stringify(map)).toString('base64');
    const js = `const x = 1;\nconst m = "APISHIELD_DEMO_000000000001";\n//# sourceMappingURL=${inline}\n`;
    writeTree(root, { 'dist/bundle.js': js });
    const result = audit(root, { entries: { main: 'dist/bundle.js' } });
    assert.equal(result.locations[0].file, 'dist/bundle.js');
    assert.equal(result.locations[0].line, 2);
    assert.deepEqual(result.locations[0].original, {
      path: 'dist/src/start.ts',
      line: 2,
      column: 8,
    });
    assert.deepEqual(result.mapErrors, []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('audit flags an invalid declared source map', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    writeTree(root, {
      'a.js': 'const m = "APISHIELD_DEMO_AAAAAAAAAAAA";\n//# sourceMappingURL=missing.js.map\n',
    });
    const result = audit(root, {});
    assert.equal(result.locations[0].original, null);
    assert.deepEqual(result.mapErrors, [{ file: 'a.js', reason: 'missing' }]);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('audit ignores symbolic links when walking the release tree', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    writeTree(root, { 'real.js': 'export const real = 1;\n' });
    fs.symlinkSync(path.join(root, 'real.js'), path.join(root, 'link.js'));
    const result = audit(root, {});
    assert.deepEqual(result.orphan, ['real.js']);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('audit counts marker columns in UTF-16 code units', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    // astral emoji occupies two UTF-16 units
    const js = 'const x = "\u{1F600}"; APISHIELD_DEMO_000000000002;\n';
    writeTree(root, { 'emoji.js': js });
    const result = audit(root, {});
    assert.equal(result.locations[0].column, 17);
    assert.equal(result.locations[0].line, 1);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('audit reports no map errors when no mapping is declared', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'apishield-'));
  try {
    writeTree(root, { 'plain.js': 'APISHIELD_DEMO_ZZZZZZZZZZZZ\n' });
    const result = audit(root, {});
    assert.deepEqual(result.mapErrors, []);
    assert.equal(result.locations[0].original, null);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

