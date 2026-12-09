import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { clean, audit } from '../searchshield.mjs';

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
});
