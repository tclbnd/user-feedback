import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanReviewForms, auditPortalBundle } from '../ethicguard.mjs';

test('cleanReviewForms validates auditHookUrl, review tracks, and consent html', () => {
  const res = cleanReviewForms({
    forms: [
      {
        id: 'irb-1',
        facultyCode: 'MED',
        auditHookUrl: 'https://irb.example.edu/hook',
        consentDocUrl: '/consent/v3',
        committeeGuideUrl: 'http://127.0.0.1/guide',
        archiveLevel: 'CAMPUS-ONLY',
        reviewTracks: [' exempt ', 'ANNUAL', 'EXEMPT', 'fast-track'],
        consentTextHtml: '<p>Voluntary participation</p><script>x()</script>',
        reviewPrintCss: 'color: #111111; behavior: url(x.htc)',
        agendaItems: [{ protocolNo: 'IRB-2026-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.tracks, 1);
  assert.equal(res.config.forms[0].archiveLevel, 'campus-only');
  assert.deepEqual(res.config.forms[0].reviewTracks, ['EXEMPT', 'ANNUAL']);
  assert.equal(res.config.forms[0].consentTextHtml, '<p>Voluntary participation</p>');
  assert.equal(res.config.forms[0].reviewPrintCss, 'color: #111111');
});

test('auditPortalBundle passes on example portal dist', () => {
  const res = auditPortalBundle(fileURLToPath(new URL('../examples/portal-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
