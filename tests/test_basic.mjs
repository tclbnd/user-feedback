import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import test from 'node:test';

function command(...args) {
  return JSON.parse(execFileSync(process.execPath, ['docshield.mjs', ...args], { encoding: 'utf8' }));
}

test('retains the public service and its description', () => {
  const result = command('clean', 'examples/spec.json');
  assert.deepEqual(result.spec.servers, [{ url: 'https://api.portal.example/v1' }]);
  assert.equal(result.spec.info.description, '<p><strong>数据目录</strong>与接入说明。</p>');
  assert.deepEqual(result.blocked, { urls: 1, keys: 0, samples: 0, rich_text: 0 });
});

test('reports an unreferenced asset in the catalog build', () => {
  const result = command('audit', 'examples/build');
  assert.deepEqual(result, {
    ok: true, orphan_assets: ['assets/retired.css'], broken_refs: [],
    sri_failures: [], import_cycles: [], secret_findings: [],
  });
});
