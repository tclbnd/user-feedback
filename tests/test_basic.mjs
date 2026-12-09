import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanMatterPolicies, auditCounselBundle } from '../lexguard.mjs';

test('cleanMatterPolicies validates endpoints, privilege levels, and brief markup', () => {
  const res = cleanMatterPolicies({
    matters: [
      {
        id: 'm-101',
        officeCode: 'sh-litigation',
        courtFilingUrl: 'https://filing.lexchambers.org/ecourt/submit',
        docketViewUrl: '/dockets/2026-civ-001',
        clauseRefUrl: 'http://127.0.0.1/clause',
        retentionRule: 'STATUTE-20Y',
        privilegeLevels: [' public ', 'SEALED', 'PUBLIC', 'bad-level!'],
        briefNoteHtml: '<p>Verified exhibit</p><script>steal()</script>',
        docketPrintCss: 'color: #1e293b; behavior: url(x.htc)',
        dockets: [{ docketNo: 'CIV-2026-001' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.levels, 1);
  assert.equal(res.config.matters[0].retentionRule, 'statute-20y');
  assert.deepEqual(res.config.matters[0].privilegeLevels, ['PUBLIC', 'SEALED']);
  assert.equal(res.config.matters[0].briefNoteHtml, '<p>Verified exhibit</p>');
  assert.equal(res.config.matters[0].docketPrintCss, 'color: #1e293b');
});

test('auditCounselBundle passes on example counsel dist', () => {
  const res = auditCounselBundle(fileURLToPath(new URL('../examples/counsel-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
});
