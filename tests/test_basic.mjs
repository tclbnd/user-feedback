import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanPolicies, auditDonorWebDist } from '../bloodguard.mjs';

test('cleanPolicies validates dispatch endpoint, bloodComponents, screenTier, and notice html', () => {
  const res = cleanPolicies({
    policies: [
      {
        id: 'pol-1',
        centerCode: 'BC-SH01',
        dispatchSyncUrl: 'https://dispatch.hemocenter.example/api/sync',
        donorGuideUrl: '/guides/plasma-prep',
        stationMapUrl: 'http://127.0.0.1/map',
        screenTier: '  NAT-DUAL ',
        bloodComponents: [' plasma ', 'RBC', 'PLASMA', 'bad1'],
        donorNoticeHtml: '<p>Hydrate well before donation</p><script>x()</script>',
        clinicBoardCss: 'color: #1e293b; behavior: url(x.htc)',
        bags: [{ bagSerial: 'BAG-2026-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.components, 1);
  assert.equal(res.config.policies[0].screenTier, 'nat-dual');
  assert.deepEqual(res.config.policies[0].bloodComponents, ['PLASMA', 'RBC']);
  assert.equal(res.config.policies[0].donorNoticeHtml, '<p>Hydrate well before donation</p>');
  assert.equal(res.config.policies[0].clinicBoardCss, 'color: #1e293b');
});

test('auditDonorWebDist passes on example donor portal dist', () => {
  const res = auditDonorWebDist(fileURLToPath(new URL('../examples/donor-web-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
