import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanBallastPolicies, auditVesselDist } from '../shipguard.mjs';

test('cleanBallastPolicies validates endpoints, modes, and pscHintHtml', () => {
  const res = cleanBallastPolicies({
    policies: [
      {
        id: 'bw-1',
        fleetCode: 'fleet-pacific',
        pscReportUrl: 'https://psc.maritime-port.example/report',
        ballastLogUrl: '/ballast/logs/entry',
        portRuleUrl: 'http://127.0.0.1/rules',
        imoStandard: 'D2-DISCHARGE',
        treatmentModes: [' uv_filter ', 'RECEPTION', 'UV_FILTER', 'bad'],
        pscHintHtml: '<p>D2 compliant</p><script>x()</script>',
        bridgeSheetCss: 'color: #0f172a; behavior: url(x.htc)',
        vessels: [{ imoNumber: 'IMO-9812345' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.modes, 1);
  assert.equal(res.config.policies[0].imoStandard, 'd2-discharge');
  assert.deepEqual(res.config.policies[0].treatmentModes, ['UV_FILTER', 'RECEPTION']);
  assert.equal(res.config.policies[0].pscHintHtml, '<p>D2 compliant</p>');
  assert.equal(res.config.policies[0].bridgeSheetCss, 'color: #0f172a');
});

test('auditVesselDist passes on example vessel dist', () => {
  const res = auditVesselDist(fileURLToPath(new URL('../examples/vessel-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
