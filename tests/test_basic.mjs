import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanLockagePolicies, auditLockDist } from '../lockguard.mjs';

test('cleanLockagePolicies validates basic endpoints, vesselClasses, releasePriority, and notice', () => {
  const res = cleanLockagePolicies({
    policies: [
      {
        id: 'lock-101',
        hubCode: 'three-gorges-north',
        lockageCallbackUrl: 'https://dispatch.river-lock.example/chambers/v1',
        transitNoticeUrl: '/notices/low-water-2026-12',
        chamberChartUrl: 'http://127.0.0.1/internal-chart',
        releasePriority: 'Priority-Convoy',
        vesselClasses: [' bulk_carrier ', 'CONTAINER_BARGE', 'BULK_CARRIER', 'skiff'],
        transitNoticeHtml: '<p>北线五级船闸枯水期错峰排档通告</p><script>steal()</script>',
        chamberSignalCss: 'color: #0b5394; behavior: url(signal.htc)',
        berths: [{ berthCode: 'TG-N-01' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.vessels, 1);
  assert.equal(res.config.policies[0].releasePriority, 'priority-convoy');
  assert.deepEqual(res.config.policies[0].vesselClasses, ['BULK_CARRIER', 'CONTAINER_BARGE']);
  assert.equal(res.config.policies[0].transitNoticeHtml, '<p>北线五级船闸枯水期错峰排档通告</p>');
  assert.equal(res.config.policies[0].chamberSignalCss, 'color: #0b5394');
});

test('auditLockDist passes on example lock console dist', () => {
  const res = auditLockDist(fileURLToPath(new URL('../examples/lock-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
