import assert from 'node:assert/strict';
import { test } from 'node:test';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { analyze, analyzeDirectory } from '../src/index.mjs';

const here = dirname(fileURLToPath(import.meta.url));

function named(report, field = 'retained_symbols') {
  return Object.fromEntries(report[field].map((row) => [row.module, row.names]));
}

function run(files, entries, manifest = { sideEffects: false }) {
  return analyze({ files: new Map(Object.entries(files)), manifest, entries });
}

test('unused named exports are eliminated on a single acyclic entry', () => {
  const report = run({
    'entry.mjs': "import { used } from './pool.mjs';\n\nexport const out = used + 1;\n",
    'pool.mjs': 'export const used = 10;\nexport const spare = 20;\n',
  }, ['entry.mjs']);
  assert.deepEqual(named(report), { 'entry.mjs': ['out'], 'pool.mjs': ['used'] });
  assert.deepEqual(named(report, 'eliminated_symbols'), { 'pool.mjs': ['spare'] });
  assert.equal(report.retained_count, 2);
  assert.equal(report.eliminated_count, 1);
});

test('a symbol reached only from a live declaration body stays alive', () => {
  const report = run({
    'entry.mjs': "import { outer } from './chain.mjs';\n\nexport const out = outer();\n",
    'chain.mjs': 'const inner = 2;\n\nexport function outer() {\n  return inner;\n}\n'
      + 'export const idle = 9;\n',
  }, ['entry.mjs']);
  assert.deepEqual(named(report)['chain.mjs'], ['inner', 'outer']);
  assert.deepEqual(named(report, 'eliminated_symbols'), { 'chain.mjs': ['idle'] });
});

test('static namespace property access keeps only the touched exports', () => {
  const report = run({
    'entry.mjs': "import * as box from './box.mjs';\n\nexport const sum = box.left + box.right;\n",
    'box.mjs': 'export const left = 1;\nexport const right = 2;\nexport const middle = 3;\n',
  }, ['entry.mjs']);
  assert.deepEqual(named(report)['box.mjs'], ['left', 'right']);
  assert.deepEqual(named(report, 'eliminated_symbols'), { 'box.mjs': ['middle'] });
});

test('a named re-export hop resolves to the original binding', () => {
  const report = run({
    'entry.mjs': "import { alias } from './hop.mjs';\n\nexport const out = alias;\n",
    'hop.mjs': "export { origin as alias } from './leaf.mjs';\n",
    'leaf.mjs': 'export const origin = 5;\nexport const other = 6;\n',
  }, ['entry.mjs']);
  assert.deepEqual(named(report)['leaf.mjs'], ['origin']);
  assert.deepEqual(named(report, 'eliminated_symbols'), { 'leaf.mjs': ['other'] });
  assert.deepEqual(report.dropped_modules, ['hop.mjs']);
});

test('a project on disk analyses with a default import and a stable digest', () => {
  const root = join(here, 'sample', 'basic');
  const first = analyzeDirectory(root, ['entry.mjs']);
  const second = analyzeDirectory(root, ['./entry.mjs']);
  assert.equal(first.ok, true);
  assert.equal(first.module_count, 3);
  assert.deepEqual(named(first), {
    'entry.mjs': ['banner'],
    'scale.mjs': ['default', 'factor'],
    'view.mjs': ['headline', 'lead'],
  });
  assert.deepEqual(named(first, 'eliminated_symbols'), {
    'scale.mjs': ['unit'],
    'view.mjs': ['spacing', 'subtitle'],
  });
  assert.equal(first.digest, second.digest);
  assert.match(first.digest, /^[0-9a-f]{16}$/);
  assert.ok(first.total_bytes < first.source_bytes);
});

test('one chunk per entry and a shared chunk for the common module', () => {
  const report = run({
    'left.mjs': "import { core } from './core.mjs';\n\nexport const l = core + 1;\n",
    'right.mjs': "import { core } from './core.mjs';\n\nexport const r = core + 2;\n",
    'core.mjs': 'export const core = 7;\n',
  }, ['left.mjs', 'right.mjs']);
  assert.deepEqual(report.chunks.map((chunk) => chunk.name), [
    'entry:left.mjs', 'entry:right.mjs', 'shared:left.mjs+right.mjs',
  ]);
  assert.deepEqual(report.chunks[2].modules, ['core.mjs']);
});
