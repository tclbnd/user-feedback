import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditPackage, cleanTemplates } from '../signguard.mjs';

test('ordinary workbench callback and an unsafe archive endpoint', () => {
  const value = { templates: [{ id: 'lease-2026', tenant: 'north', callbackUrl: '/callback/sign',
    archiveUrl: 'http://archive.example.com/vault', annotationHtml: '<b>逐页签章</b>' }] };
  const expected = { templates: [{ id: 'lease-2026', tenant: 'north', callbackUrl: '/callback/sign',
    annotationHtml: '<b>逐页签章</b>' }] };
  assert.deepEqual(cleanTemplates(value), { ok: true, config: expected,
    removed: { addresses: 1, headers: 0, keys: 0, policies: 0 },
    duplicate_fields: [], approval_cycles: [] });
});

test('published signing package with one annotation component', () => {
  const folder = fileURLToPath(new URL('../examples/package/', import.meta.url));
  assert.deepEqual(auditPackage(folder), { ok: true, orphan_assets: [], broken_refs: [],
    sri_issues: [], module_cycles: [], credential_locations: [] });
});
