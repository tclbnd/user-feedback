import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanBoardingConfig, auditKioskUi } from '../boardingguard.mjs';

test('cleanBoardingConfig checks endpoints, channels, and notice html', () => {
  const res = cleanBoardingConfig({
    flights: [
      {
        flightId: 'fl-1',
        carrier: 'CA',
        gateCode: 'T3-A12',
        dcsWebhookUrl: 'https://dcs.example.com/notify',
        boardingPassUrl: '/pass/fl-1',
        baggageTagUrl: 'http://127.0.0.1/tag',
        bcbpSigAlg: 'ES256',
        allowedChannels: [' kiosk ', 'MOBILE', 'KIOSK', 'SMS'],
        boardingNoticeHtml: '<p>Boarding at T3</p><script>x()</script>',
        passCardCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.channels, 1);
  assert.equal(res.config.flights[0].bcbpSigAlg, 'es256');
  assert.deepEqual(res.config.flights[0].allowedChannels, ['KIOSK', 'MOBILE']);
  assert.equal(res.config.flights[0].boardingNoticeHtml, '<p>Boarding at T3</p>');
  assert.equal(res.config.flights[0].passCardCss, 'color: #111111');
});

test('auditKioskUi passes on example kiosk dist', () => {
  const res = auditKioskUi(new URL('../examples/kiosk-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
