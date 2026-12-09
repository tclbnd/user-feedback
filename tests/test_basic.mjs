import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanLedgerConfig, auditFinanceUi } from '../ledgerguard.mjs';

test('cleanLedgerConfig checks urls, currencies, and memo html', () => {
  const res = cleanLedgerConfig({
    ledgers: [
      {
        ledgerId: 'lg-1',
        entity: 'cn-hq',
        voucherNo: 'VCH-01',
        erpCallbackUrl: 'https://erp.example.com/post',
        voucherViewUrl: '/vouchers/lg-1',
        attachmentUrl: 'http://127.0.0.1/inv.pdf',
        signAlg: 'SM2-SM3',
        allowedCurrencies: [' cny ', 'USD', 'CNY', 'BTC'],
        memoHtml: '<p>Approved</p><script>x()</script>',
        reportCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.urls, 1);
  assert.equal(res.removed.currencies, 1);
  assert.equal(res.config.ledgers[0].signAlg, 'sm2-sm3');
  assert.deepEqual(res.config.ledgers[0].allowedCurrencies, ['CNY', 'USD']);
  assert.equal(res.config.ledgers[0].memoHtml, '<p>Approved</p>');
  assert.equal(res.config.ledgers[0].reportCss, 'color: #111111');
});

test('auditFinanceUi passes on example finance dist', () => {
  const res = auditFinanceUi(new URL('../examples/finance-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
