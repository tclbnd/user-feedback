import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { audit, clean } from '../feedshield.mjs';

test('clean keeps a public feed and ordinary summary', () => {
  const value = JSON.parse(readFileSync(new URL('../examples/subscriptions.json', import.meta.url), 'utf8'));
  const result = clean(value);
  assert.equal(result.config.channels.morning.subscriptions[0].url, 'https://feeds.bay.example/daily');
  assert.equal(result.config.channels.morning.summaryHtml, '<p>晨间<strong>速览</strong></p>');
  assert.equal(result.blocked.urls, 1);
});

test('audit accepts an intact entry and its module', () => {
  const root = fileURLToPath(new URL('../examples/release', import.meta.url));
  const result = audit(root);
  assert.equal(result.ok, true);
  assert.deepEqual(result.broken_refs, []);
  assert.deepEqual(result.integrity_failures, []);
});
