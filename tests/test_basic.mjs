import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanPolicies, auditOpacDist } from '../libguard.mjs';

test('cleanPolicies validates endpoints, tiers, copyPolicy, and notice html', () => {
  const res = cleanPolicies({
    policies: [
      {
        id: 'ill-main-01',
        branchId: 'branch-central',
        illRelayUrl: 'https://ill.metrolib.org/relay/v1',
        catalogLinkUrl: '/catalog/search',
        readingRoomUrl: 'http://127.0.0.1/room',
        copyPolicy: ' HOME-14D ',
        loanTiers: [' general ', 'RARE_BOOK', 'GENERAL', 123],
        readerNoticeHtml: '<p>凭读者证借阅</p><script>x()</script>',
        kioskNoticeCss: 'color: #1f2937; behavior: url(x.htc)',
        holdings: [{ callNumber: 'TP312-A1' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.tiers, 1);
  assert.equal(res.config.policies[0].copyPolicy, 'home-14d');
  assert.deepEqual(res.config.policies[0].loanTiers, ['GENERAL', 'RARE_BOOK']);
  assert.equal(res.config.policies[0].readerNoticeHtml, '<p>凭读者证借阅</p>');
  assert.equal(res.config.policies[0].kioskNoticeCss, 'color: #1f2937');
});

test('auditOpacDist passes on example opac dist', () => {
  const res = auditOpacDist(fileURLToPath(new URL('../examples/opac-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
