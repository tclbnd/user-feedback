import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { after, test } from 'node:test';
import { auditBundle } from '../castshield.mjs';

const root = mkdtempSync(join(tmpdir(), 'castshield-'));
after(() => rmSync(root, { recursive: true, force: true }));

function write(rel, content) {
  const absolute = join(root, rel);
  mkdirSync(dirname(absolute), { recursive: true });
  writeFileSync(absolute, content);
}

function sri(rel, algorithm = 'sha384') {
  const data = Buffer.from(contents[rel]);
  return algorithm + '-' + createHash(algorithm).update(data).digest('base64');
}

const contents = {
  'pages/shell.html': '<html>shell</html>\n',
  'chunks/reach-a.js': 'export const a = 1;\n',
  'chunks/reach-b.js': 'export const b = 2;\n',
  'chunks/orphan.js': 'export const orphan = true;\n',
  'chunks/leak.js':
    "const token = 'CASTSHIELD_SAMPLE_ABCDEF0123456789';\n" +
    'console.log(token);\n' +
    '//# sourceMappingURL=../maps/leak.js.map\n',
  'art/cover.txt': 'cover bytes\n',
  'maps/leak.js.map': JSON.stringify({
    version: 3,
    sources: ['../src/leak.ts'],
    mappings: 'AAAA,OAAOA,CAAC,GAAG,YAAa,CAAC',
  }),
};
for (const [rel, data] of Object.entries(contents)) write(rel, data);
write('chunks/loose.txt', 'not declared anywhere\n');

const manifest = {
  shells: {
    app: { file: 'pages/shell.html', sri: sri('pages/shell.html'), needs: ['reach-a'] },
    weak: { file: 'pages/shell.html', sri: 'sha256-AAAA' },
  },
  bundles: {
    'reach-a': {
      file: 'chunks/reach-a.js',
      sri: sri('chunks/reach-a.js'),
      needs: ['reach-b', 'cycle-x'],
    },
    'reach-b': { file: 'chunks/reach-b.js', sri: sri('chunks/reach-b.js') },
    'cycle-x': {
      file: 'chunks/reach-a.js', sri: sri('chunks/reach-a.js'), needs: ['cycle-y'],
    },
    'cycle-y': {
      file: 'chunks/reach-b.js', sri: sri('chunks/reach-b.js'), needs: ['cycle-x'],
    },
    unreached: { file: 'chunks/orphan.js', sri: sri('chunks/orphan.js') },
    leak: { file: 'chunks/leak.js', sri: sri('chunks/leak.js') },
    mismatch: {
      file: 'chunks/reach-a.js',
      sri: 'sha384-' + Buffer.alloc(48, 'x').toString('base64'),
    },
    absent: { file: 'chunks/missing.js' },
    escaping: { file: '../outside.txt' },
    malformed: { file: 'chunks//double.js' },
  },
  albums: {
    morning: {
      shell: 'app',
      widgets: { player: 'reach-a', leak: 'leak', ghost: 'no-such' },
      artwork: ['art/cover.txt', 'art/missing.png'],
    },
    orphanAlbum: { shell: 'no-shell', widgets: {} },
  },
};
write('cast-bundle.json', JSON.stringify(manifest));

const result = auditBundle(root);

test('lists unlisted regular files but ignores source maps', () => {
  assert.deepEqual(result.unlisted_files, ['chunks/loose.txt']);
});

test('marks unreachable bundles', () => {
  assert.deepEqual(result.unreached_bundles,
    ['absent', 'escaping', 'malformed', 'mismatch', 'unreached']);
});

test('reports absent and out-of-bundle paths', () => {
  const reasons = new Map(result.path_issues.map((i) => [i.path, i.reason]));
  assert.equal(reasons.get('chunks/missing.js'), 'absent');
  assert.equal(reasons.get('art/missing.png'), 'absent');
  assert.equal(reasons.get('../outside.txt'), 'out_of_bundle');
  assert.equal(reasons.get('chunks//double.js'), 'out_of_bundle');
});

test('reports missing dependencies for shells, widgets and albums', () => {
  const keys = result.missing_deps.map((d) => d.owner + '->' + d.need).sort();
  assert.deepEqual(keys, [
    'album:morning:widget:ghost->no-such',
    'album:orphanAlbum:shell->no-shell',
  ]);
});

test('reports weak and mismatched SRI only for present in-bundle files', () => {
  const byOwner = new Map(result.sri_issues.map((i) => [i.owner, i.reason]));
  assert.equal(byOwner.get('shell:weak'), 'weak');
  assert.equal(byOwner.get('bundle:mismatch'), 'mismatch');
  assert.ok(!byOwner.has('bundle:absent'));
  assert.ok(!byOwner.has('bundle:escaping'));
});

test('enumerates dependency cycles with canonical rotation', () => {
  assert.ok(result.dep_cycles.some((c) =>
    JSON.stringify(c) === JSON.stringify(['cycle-x', 'cycle-y', 'cycle-x'])));
});

test('locates sample credentials and maps the origin without echoing it', () => {
  assert.equal(result.leak_sites.length, 1);
  const leak = result.leak_sites[0];
  assert.equal(leak.file, 'chunks/leak.js');
  assert.equal(leak.line, 1);
  assert.equal(leak.column, 16);
  assert.equal(leak.origin_line, 1);
  assert.equal(leak.origin_column, 12);
  assert.ok(leak.origin.endsWith('/src/leak.ts'), leak.origin);
  assert.ok(!JSON.stringify(leak).includes('CASTSHIELD_SAMPLE'));
});

test('audit still reports ok:true even when findings exist', () => {
  assert.equal(result.ok, true);
});
