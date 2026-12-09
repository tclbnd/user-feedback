import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { test } from 'node:test';

const cli = (...args) => JSON.parse(execFileSync(process.execPath, ['repoguard.mjs', ...args], {
  cwd: new URL('../', import.meta.url), encoding: 'utf8',
}));

test('catalog keeps public harvest and local dataset links', () => {
  const row = cli('clean', 'examples/catalog.json').catalog.datasets[0];
  assert.match(row.harvestUrl, /^https:\/\//);
  assert.equal(row.landingUrl, '/datasets/atlas-2026');
});

test('portal example has its published entry', () => {
  const out = cli('audit', 'examples/portal-export');
  assert.deepEqual(out.broken_refs, []);
  assert.deepEqual(out.sri_issues, []);
});
