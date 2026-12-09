import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanTrialConfig, auditTrialUi } from '../trialguard.mjs';

test('cleanTrialConfig checks endpoints, phases, and consent html', () => {
  const res = cleanTrialConfig({
    trials: [
      {
        trialId: 'tr-1',
        sponsor: 'bio-global',
        crfCode: 'CRF-01',
        edcWebhookUrl: 'https://edc.example.com/hook',
        consentViewUrl: '/consent/tr-1',
        visitGuideUrl: 'http://127.0.0.1/visit',
        eSignAlg: 'ES256',
        trialPhases: [' phase_ii ', 'PHASE_III', 'PHASE_II', 'DRAFT'],
        consentHtml: '<p>Informed consent</p><script>x()</script>',
        formCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.phases, 1);
  assert.equal(res.config.trials[0].eSignAlg, 'es256');
  assert.deepEqual(res.config.trials[0].trialPhases, ['PHASE_II', 'PHASE_III']);
  assert.equal(res.config.trials[0].consentHtml, '<p>Informed consent</p>');
  assert.equal(res.config.trials[0].formCss, 'color: #111111');
});

test('auditTrialUi passes on example trial dist', () => {
  const res = auditTrialUi(new URL('../examples/trial-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
