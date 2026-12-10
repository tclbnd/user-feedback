import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanReservePolicies, auditReserveDist } from '../parkguard.mjs';

test('cleanReservePolicies validates basic endpoints, speciesTiers, patrolTier, and bulletin', () => {
  const res = cleanReservePolicies({
    policies: [
      {
        id: 'station-101',
        zoneCode: 'wolong-core',
        cameraAlertUrl: 'https://alerts.park-reserve.example/camera/v1',
        patrolNoticeUrl: '/notices/migration-2026-09',
        habitatMapUrl: 'http://127.0.0.1/internal-map',
        patrolTier: 'Ranger-Dispatch',
        speciesTiers: [' national_class_i ', 'KEYSTONE_PREDATOR', 'NATIONAL_CLASS_I', 'unlisted'],
        patrolBulletinHtml: '<p>核心区雪豹活动红外通告</p><script>steal()</script>',
        markerSignCss: 'color: #1b4332; behavior: url(sign.htc)',
        cameras: [{ cameraCode: 'WL-CAM-01' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.tiers, 1);
  assert.equal(res.config.policies[0].patrolTier, 'ranger-dispatch');
  assert.deepEqual(res.config.policies[0].speciesTiers, ['NATIONAL_CLASS_I', 'KEYSTONE_PREDATOR']);
  assert.equal(res.config.policies[0].patrolBulletinHtml, '<p>核心区雪豹活动红外通告</p>');
  assert.equal(res.config.policies[0].markerSignCss, 'color: #1b4332');
});

test('auditReserveDist passes on example reserve portal dist', () => {
  const res = auditReserveDist(fileURLToPath(new URL('../examples/reserve-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
