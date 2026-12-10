import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanResearchPolicies, auditPortalDist } from '../resguard.mjs';

test('cleanResearchPolicies validates endpoints, clientTiers, ratingScale, and disclaimer', () => {
  const res = cleanResearchPolicies({
    policies: [
      {
        id: 'rp-101',
        deskCode: 'equity-hk',
        complianceFeedUrl: 'https://compliance.finhub.example/feed/v2',
        reportPdfUrl: '/portal/reports/2026-q4.pdf',
        analystBioUrl: 'http://127.0.0.1/internal-bio',
        ratingScale: 'Buy-Hold-Sell',
        clientTiers: [' institutional ', 'PRO_INVESTOR', 'INSTITUTIONAL', 'guest'],
        disclaimerHtml: '<p>Institutional research only</p><script>steal()</script>',
        watermarkCss: 'color: #1f2937; behavior: url(wm.htc)',
        reports: [{ reportCode: 'EQ-2026-101' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.tiers, 1);
  assert.equal(res.config.policies[0].ratingScale, 'buy-hold-sell');
  assert.deepEqual(res.config.policies[0].clientTiers, ['INSTITUTIONAL', 'PRO_INVESTOR']);
  assert.equal(res.config.policies[0].disclaimerHtml, '<p>Institutional research only</p>');
  assert.equal(res.config.policies[0].watermarkCss, 'color: #1f2937');
});

test('auditPortalDist passes on example portal bundle', () => {
  const res = auditPortalDist(fileURLToPath(new URL('../examples/portal-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
