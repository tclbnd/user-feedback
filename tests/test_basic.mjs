import assert from 'node:assert/strict';
import { test } from 'node:test';
import { auditBuild, cleanTheme } from '../themeshield.mjs';

test('public brand assets and ordinary labels', () => {
  const { theme, issues } = cleanTheme({
    tokens: { '--brand': '#123' },
    fonts: { brand: 'https://cdn.example.com/brand.woff2', old: 'http://cdn.example.com/old.woff2' },
    header: '<p>Welcome <a href="/help">Help</a></p>',
  });
  assert.equal(theme.tokens['--brand'], '#123');
  assert.equal(theme.fonts.brand, 'https://cdn.example.com/brand.woff2');
  assert.equal(theme.header, '<p>Welcome <a href="/help">Help</a></p>');
  assert.deepEqual(issues, [{ path: '/fonts/old', code: 'invalid-asset' }]);
});

test('sample keeps its declared resources and digests', () => {
  const report = auditBuild('examples/build');
  assert.deepEqual(report.missingFiles, []);
  assert.deepEqual(report.integrity, [
    { module: 'footer', status: 'ok' }, { module: 'portal', status: 'ok' },
  ]);
});
