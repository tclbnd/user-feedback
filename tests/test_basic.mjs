import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditCockpit, cleanCockpit } from '../cockpitguard.mjs';

test('imports a dashboard card and removes an unsupported address', () => {
  const { config, removed } = cleanCockpit({ cockpitApps: [
    { appId: 'route', cardActionUrl: '/cockpit/route', mediaPosterUrl: 'file:///poster', signAlg: 'ES256' },
  ] });
  assert.deepEqual(config.cockpitApps, [{ appId: 'route', cardActionUrl: '/cockpit/route', signAlg: 'es256' }]);
  assert.equal(removed.addresses, 1);
});

test('opens a signed navigation release', () => {
  const report = auditCockpit(fileURLToPath(new URL('../examples/车端发布', import.meta.url)));
  assert.equal(report.ok, true);
  assert.deepEqual(report.broken_refs, []);
  assert.deepEqual(report.sri_issues, []);
});
