import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanHeatingPolicies, auditThermalDist } from '../heatguard.mjs';

test('cleanHeatingPolicies validates endpoints, supply modes, and notice html', () => {
  const res = cleanHeatingPolicies({
    policies: [
      {
        id: 'hx-01',
        districtCode: 'west-grid',
        boilerDispatchUrl: 'https://dispatch.northheat.example/boiler',
        outageNoticeUrl: '/notices/flush',
        tempCurveUrl: 'http://127.0.0.1/curve',
        pipeLoop: 'PRIMARY-WATER',
        supplyModes: [' normal ', 'COLD_SNAP', 'NORMAL', 'bad'],
        outageBodyHtml: '<p>Valve check</p><script>x()</script>',
        boardStyleCss: 'color: #0f172a; behavior: url(a.htc)',
        stations: [{ stationTag: 'HX-01' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.modes, 1);
  assert.equal(res.config.policies[0].pipeLoop, 'primary-water');
  assert.deepEqual(res.config.policies[0].supplyModes, ['NORMAL', 'COLD_SNAP']);
  assert.equal(res.config.policies[0].outageBodyHtml, '<p>Valve check</p>');
  assert.equal(res.config.policies[0].boardStyleCss, 'color: #0f172a');
});

test('auditThermalDist passes on example thermal dist', () => {
  const res = auditThermalDist(fileURLToPath(new URL('../examples/thermal-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
