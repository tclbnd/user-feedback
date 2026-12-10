import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanSatPolicies, auditGroundDist } from '../satguard.mjs';

test('cleanSatPolicies validates endpoints, tiers, mode, and metadata markup', () => {
  const res = cleanSatPolicies({
    policies: [
      {
        id: 'pol-1',
        constellationId: 'xingtu-leo',
        downlinkNotifyUrl: 'https://downlink.orbital-hub.example/v1/notify',
        quicklookUrl: '/quicklooks/scene-1',
        orbitCatalogUrl: 'http://127.0.0.1/catalog',
        sensorMode: 'PAN-05M',
        licenseTiers: [' open_edu ', 'COMMERCIAL', 'OPEN_EDU', 'bad-99'],
        metadataNoteHtml: '<p>Orbit ready</p><script>x()</script>',
        viewerHudCss: 'color: #0f172a; behavior: url(x.htc)',
        scenes: [{ sceneId: 'XT01-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.tiers, 1);
  assert.equal(res.config.policies[0].sensorMode, 'pan-05m');
  assert.deepEqual(res.config.policies[0].licenseTiers, ['OPEN_EDU', 'COMMERCIAL']);
  assert.equal(res.config.policies[0].metadataNoteHtml, '<p>Orbit ready</p>');
  assert.equal(res.config.policies[0].viewerHudCss, 'color: #0f172a');
});

test('auditGroundDist passes on example ground ui dist', () => {
  const res = auditGroundDist(fileURLToPath(new URL('../examples/ground-ui-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
