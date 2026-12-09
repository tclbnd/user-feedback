import assert from 'node:assert/strict';
import fs from 'node:fs';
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
