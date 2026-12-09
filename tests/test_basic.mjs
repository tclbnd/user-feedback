import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { audit, clean } from '../helpshield.mjs';

test('keeps ordinary article content and its public reference', () => {
  const config = { locales: { es: { articles: [{
    body: '<p>Primeros pasos</p><script>preview()</script>',
    references: [{ href: 'https://docs.harbor.example/start' }],
  }] } } };
  const actual = JSON.parse(JSON.stringify(clean(config)));
  assert.equal(actual.config.locales.es.articles[0].body, '<p>Primeros pasos</p>');
  assert.deepEqual(actual.config.locales.es.articles[0].references, config.locales.es.articles[0].references);
});

test('reads the published landing page and lists an unused badge', () => {
  const root = fileURLToPath(new URL('../examples/site/', import.meta.url));
  const result = audit(root);
  assert.deepEqual(result.missing, []);
  assert.deepEqual(result.orphans, ['badge.txt']);
  assert.deepEqual(result.integrity, []);
});
