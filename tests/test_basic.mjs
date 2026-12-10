import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { test } from 'node:test';

test('可以读取网厅策略并返回 JSON', () => {
  const output = execFileSync(process.execPath, ['fundguard.mjs', 'clean', 'examples/strategy.json']);
  const result = JSON.parse(output);
  assert.equal(result.ready, true);
  assert.equal(result.housingConfig.strategies[0].cityCode, '3301');
});
