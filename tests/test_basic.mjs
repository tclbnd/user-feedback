import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanPolicies, auditVerifyBundle } from '../certguard.mjs';

test('cleanPolicies checks endpoints, scopes, and notice html', () => {
  const res = cleanPolicies({
    policies: [
      {
        policyId: 'p-1',
        authority: 'civic-ca',
        serialNo: 'SN-001',
        ocspUrl: 'https://ocsp.example.com/status',
        verifyPageUrl: '/verify/doc',
        revocationListUrl: 'http://127.0.0.1/crl',
        sealAlg: 'SM2-SM3',
        trustScopes: [' identity ', 'TAX', 'IDENTITY', 'ROOT'],
        verifyNoticeHtml: '<p>Valid</p><script>x()</script>',
        stampCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.scopes, 1);
  assert.equal(res.config.policies[0].sealAlg, 'sm2-sm3');
  assert.deepEqual(res.config.policies[0].trustScopes, ['IDENTITY', 'TAX']);
  assert.equal(res.config.policies[0].verifyNoticeHtml, '<p>Valid</p>');
  assert.equal(res.config.policies[0].stampCss, 'color: #111111');
});

test('auditVerifyBundle passes on example verify dist', () => {
  const res = auditVerifyBundle(new URL('../examples/verify-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
