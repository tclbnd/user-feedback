import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const cwd = fileURLToPath(new URL('..', import.meta.url));
const cli = (command, path) => JSON.parse(execFileSync(process.execPath, ['edgeshield.mjs', command, path], { cwd }));

test('keeps a public rewrite, exact cache rule and regional header', () => {
  const report = cli('clean', 'examples/alerts.json');
  assert.equal(report.ok, true);
  assert.deepEqual(report.routes[0], {
    id: 'forecast', from: '/news/current', to: 'https://bulletin.example.test/coast', mode: 'rewrite', access: 'public',
  });
  assert.equal(report.cache[0].path, '/news/current');
  assert.equal(report.cache[0].ttl, 120);
  assert.deepEqual(report.cache[0].vary, ['accept-language']);
  assert.deepEqual(report.responseHeaders, { 'x-district': 'harbor' });
});

test('finds archived assets and missing middleware', () => {
  const report = cli('audit', 'examples/release');
  assert.deepEqual(report.orphan_assets, ['edge/old.css']);
  assert.deepEqual(report.broken_refs, [{ id: 'status', ref: 'edge/status.mjs', reason: 'missing_file' }]);
  assert.deepEqual(report.sri_failures, []);
});
