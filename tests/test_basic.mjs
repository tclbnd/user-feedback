import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

const cwd = fileURLToPath(new URL('..', import.meta.url));
const call = (...args) => JSON.parse(execFileSync(process.execPath, ['fireguard.mjs', ...args], { cwd }));

test('clean reads a patrol sheet and retains sector identifiers', () => {
  const sheet = call('clean', 'examples/ridge-patrol.json');
  assert.equal(sheet.ok, true);
  assert.deepEqual(sheet.config.patrolPolicies.map(policy => policy.sectorId), ['ridge-west', 'ridge-east']);
});

test('audit accepts a forestry release directory', () => {
  const result = call('audit', 'examples/forestry-release');
  assert.equal(result.ok, true);
  assert.ok(Array.isArray(result.broken_refs));
  assert.ok(Array.isArray(result.fire_key_origins));
});
