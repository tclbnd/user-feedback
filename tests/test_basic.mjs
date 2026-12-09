import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanCheckouts, auditCheckoutDist } from '../payguard.mjs';

test('cleanCheckouts validates notifyUrl, currencies, and notice html', () => {
  const res = cleanCheckouts({
    checkouts: [
      {
        id: 'co-1',
        merchant: 'm-global',
        notifyUrl: 'https://pay.example.com/hook',
        returnUrl: '/orders/success',
        cancelUrl: 'http://127.0.0.1/cancel',
        signatureAlg: 'HMAC-SHA256',
        allowedCurrencies: [' usd ', 'EUR', 'USD', 'bad1'],
        checkoutNoticeHtml: '<p>Secured</p><script>x()</script>',
        themeCss: 'color: #111111; behavior: url(x.htc)',
        items: [{ skuCode: 'SKU-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.currencies, 1);
  assert.equal(res.config.checkouts[0].signatureAlg, 'hmac-sha256');
  assert.deepEqual(res.config.checkouts[0].allowedCurrencies, ['USD', 'EUR']);
  assert.equal(res.config.checkouts[0].checkoutNoticeHtml, '<p>Secured</p>');
  assert.equal(res.config.checkouts[0].themeCss, 'color: #111111');
});

test('auditCheckoutDist passes on example checkout dist', () => {
  const res = auditCheckoutDist(new URL('../examples/checkout-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
