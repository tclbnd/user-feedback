import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanElevatorPolicies, auditMaintBundle } from '../liftguard.mjs';

test('cleanElevatorPolicies validates endpoints, scopes, rescue tip html, and banner css', () => {
  const res = cleanElevatorPolicies({
    policies: [
      {
        id: 'lp-1',
        buildingCode: 'tower-north-01',
        rescueWebhookUrl: 'https://rescue.elev-grid.example/hook',
        inspectionGuideUrl: '/guides/monthly-check',
        shaftNoticeUrl: 'http://127.0.0.1/shaft-notice',
        faultTier: ' TRAPPED-P0 ',
        serviceScopes: [' routine ', 'RESCUE', 'ROUTINE', 'bad-1'],
        rescueTipHtml: '<p>Stay calm and press alarm</p><script>x()</script>',
        cabinBannerCss: 'color: #1f2937; behavior: url(legacy.htc)',
        elevators: [{ elevatorRegNo: '3110-SH-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.scopes, 1);
  assert.equal(res.config.policies[0].faultTier, 'trapped-p0');
  assert.deepEqual(res.config.policies[0].serviceScopes, ['ROUTINE', 'RESCUE']);
  assert.equal(res.config.policies[0].rescueTipHtml, '<p>Stay calm and press alarm</p>');
  assert.equal(res.config.policies[0].cabinBannerCss, 'color: #1f2937');
});

test('auditMaintBundle passes on example maintenance bundle', () => {
  const res = auditMaintBundle(fileURLToPath(new URL('../examples/maint-bundle', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
