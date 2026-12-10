import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanRoamingPolicies, auditEvseMiniDist } from '../evguard.mjs';

test('cleanRoamingPolicies validates roaming endpoints, connector types, billing rule, and tariff html', () => {
  const res = cleanRoamingPolicies({
    policies: [
      {
        id: 'rp-1',
        operatorId: 'op-east',
        roamingPushUrl: 'https://ocpi.voltgrid.example/v2/push',
        tariffTableUrl: '/tariffs/east-peak',
        stationGuideUrl: 'http://127.0.0.1/guide',
        billingRule: ' TOU-TIER ',
        connectorTypes: [' gbt_dc ', 'CCS2', 'GBT_DC', 'TYPE_UNKNOWN'],
        tariffNoteHtml: '<p>Peak rate</p><script>x()</script>',
        chargerCardCss: 'color: #0f172a; behavior: url(x.htc)',
        chargers: [{ evseCode: 'EVSE-EAST-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.types, 1);
  assert.equal(res.config.policies[0].billingRule, 'tou-tier');
  assert.deepEqual(res.config.policies[0].connectorTypes, ['GBT_DC', 'CCS2']);
  assert.equal(res.config.policies[0].tariffNoteHtml, '<p>Peak rate</p>');
  assert.equal(res.config.policies[0].chargerCardCss, 'color: #0f172a');
});

test('auditEvseMiniDist passes on example evse miniapp dist', () => {
  const res = auditEvseMiniDist(fileURLToPath(new URL('../examples/evse-mini-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
