import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditRelease, cleanConfig } from '../promoshield.mjs';

test('ordinary landing page action and unsafe poster', () => {
  const value = { activities: [{ id: 'sunrise', market: 'north', buttonUrl: '/claim',
    posterUrl: 'http://media.example.com/banner.png', copyHtml: '<b>早场券</b>' }] };
  const expected = { activities: [{ id: 'sunrise', market: 'north', buttonUrl: '/claim',
    copyHtml: '<b>早场券</b>' }] };
  assert.deepEqual(cleanConfig(value), { ok: true, config: expected,
    removed: { addresses: 1, keys: 0 }, duplicate_codes: [], exclusion_cycles: [] });
});

test('published landing page with an optional component', () => {
  const folder = fileURLToPath(new URL('../examples/published/', import.meta.url));
  assert.deepEqual(auditRelease(folder), { ok: true, orphan_assets: [],
    broken_refs: [], integrity_failures: [], module_cycles: [], credential_locations: [] });
});
