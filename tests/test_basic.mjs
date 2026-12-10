import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanPatrolPolicies, auditGalleryDist } from '../tunnelguard.mjs';

test('cleanPatrolPolicies validates endpoints, cabinTypes, admissionMode, and notice markup', () => {
  const res = cleanPatrolPolicies({
    policies: [
      {
        id: 'tg-101',
        zoneCode: 'zone-east-1',
        robotTelemetryUrl: 'https://telemetry.metro-gallery.example/robot/v2',
        workOrderGuideUrl: '/gallery/guides/patrol-sop-2026.html',
        cabinMapUrl: 'http://127.0.0.1/internal-map',
        admissionMode: 'Rail-Autonomous',
        cabinTypes: [' power_cable ', 'GAS_PIPELINE', 'POWER_CABLE', 'sewer'],
        workNoticeHtml: '<p>Check O2 level before patrol</p><script>steal()</script>',
        patrolPanelCss: 'color: #1f2937; behavior: url(panel.htc)',
        compartments: [{ compartmentNo: 'E1-FC-101' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.cabins, 1);
  assert.equal(res.config.policies[0].admissionMode, 'rail-autonomous');
  assert.deepEqual(res.config.policies[0].cabinTypes, ['POWER_CABLE', 'GAS_PIPELINE']);
  assert.equal(res.config.policies[0].workNoticeHtml, '<p>Check O2 level before patrol</p>');
  assert.equal(res.config.policies[0].patrolPanelCss, 'color: #1f2937');
});

test('auditGalleryDist passes on example gallery-ops bundle', () => {
  const res = auditGalleryDist(fileURLToPath(new URL('../examples/gallery-ops-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
