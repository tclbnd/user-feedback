import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanQuotas, auditFisheryDist } from '../fishguard.mjs';

test('cleanQuotas validates endpoints, catch zones, gear type, and notice markup', () => {
  const res = cleanQuotas({
    quotas: [
      {
        id: 'qt-01',
        harborCode: 'ZS-PT',
        vmsReportUrl: 'https://vms.oceanfishery.example/v2/report',
        quotaTableUrl: '/quotas/2026/pelagic',
        portNoticeUrl: 'http://127.0.0.1/notice',
        gearType: 'LongLine',
        catchZones: [' coastal ', 'HIGH_SEAS', 'COASTAL', 'BAD'],
        maritimeNoticeHtml: '<p>Safe berth</p><script>x()</script>',
        dockBoardCss: 'color: #0f172a; behavior: url(x.htc)',
        vessels: [{ vesselRegNo: 'ZJ-YU-8021' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.zones, 1);
  assert.equal(res.config.quotas[0].gearType, 'longline');
  assert.deepEqual(res.config.quotas[0].catchZones, ['COASTAL', 'HIGH_SEAS']);
  assert.equal(res.config.quotas[0].maritimeNoticeHtml, '<p>Safe berth</p>');
  assert.equal(res.config.quotas[0].dockBoardCss, 'color: #0f172a');
});

test('auditFisheryDist passes on example fishery UI dist', () => {
  const res = auditFisheryDist(fileURLToPath(new URL('../examples/fishery-ui-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
