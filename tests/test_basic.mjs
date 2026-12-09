import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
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

test('sample theme strips embeds and keeps text after comments', () => {
  const { theme, issues } = cleanTheme(JSON.parse(
    readFileSync('examples/theme.json', 'utf8'),
  ));
  assert.equal(theme.footer, '<small>工作台</small>');
  assert.equal(theme.header, '<strong>员工门户</strong> <a href="/help">帮助</a>');
  assert.equal(theme.css, ':root { color: var(--accent) } .banner { padding: 1rem }');
  assert.deepEqual(issues, [{ path: '/fonts/local', code: 'invalid-asset' }]);
});

test('sample build reports deep orphans, one cycle, and mappings', () => {
  const report = auditBuild('examples/build');
  assert.deepEqual(report.orphans, ['retired/old/mark.txt']);
  assert.deepEqual(report.cycles, [['footer', 'portal']]);
  assert.deepEqual(report.mappings, [
    {
      module: 'footer', token: 'FOOTER_BADGE',
      generated: { line: 0, column: 6 },
      original: { source: 'theme/footer.css', line: 2, column: 1 },
    },
    {
      module: 'portal', token: 'THEME_SWATCH',
      generated: { line: 0, column: 6 },
      original: { source: '../src/brand.ts', line: 2, column: 2 },
    },
  ]);
});

test('hostile urls, attributes, and encodings are neutralized', () => {
  const { theme } = cleanTheme({
    fonts: {
      good: 'https://cdn.example.com/a.woff2',
      userinfo: 'https://@cdn.example.com/a.woff2',
      escape: 'https://cdn.example.com/%2e%2e/a.woff2',
      internal: 'https://192.168.0.1/a.woff2',
      mapped: 'https://[::ffff:10.0.0.1]/a.woff2',
    },
    header: '<a href="jav&#97;script:alert(1)" onclick="x()">x</a>'
      + '<a href="//evil.example/x">y</a><a href="/ok" title="t">z</a>',
  });
  assert.deepEqual(Object.keys(theme.fonts), ['good']);
  assert.equal(theme.header, '<a>x</a><a>y</a><a href="/ok" title="t">z</a>');
});
