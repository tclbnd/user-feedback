import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditBuild, cleanDashboard } from '../chartshield.mjs';

test('keeps ordinary labels and a site drilldown', () => {
  const chart = { legendTemplate: '<strong>季度</strong>', drillUrl: '/sales', callbackUrl: 'http://charts.example' };
  const result = cleanDashboard({ chart });
  assert.deepEqual(result.dashboard.chart, { legendTemplate: chart.legendTemplate, drillUrl: chart.drillUrl });
  assert.equal(result.removed.urls, 1);
});

test('recognizes the published entry and a retired top-level asset', () => {
  const result = auditBuild(fileURLToPath(new URL('../examples/build', import.meta.url)));
  assert.deepEqual(result.broken_refs, []);
  assert.ok(result.orphan_assets.includes('assets/old.txt'));
  assert.deepEqual(result.sri_failures, []);
});
