import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanWikiConfig, auditWikiUi } from '../wikiguard.mjs';

test('cleanWikiConfig checks urls, roles, and comment html', () => {
  const res = cleanWikiConfig({
    spaces: [
      {
        spaceId: 'sp-1',
        org: 'acme',
        pathKey: 'eng-docs',
        auditWebhookUrl: 'https://audit.example.com/hook',
        embedPreviewUrl: '/preview/sp-1',
        exportAssetUrl: 'http://127.0.0.1/export.zip',
        exportSigAlg: 'ECDSA-SHA256',
        allowedRoles: [' editor ', 'VIEWER', 'EDITOR', 'ROOT'],
        pageCommentHtml: '<p>Looks good</p><script>x()</script>',
        themeCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.urls, 1);
  assert.equal(res.removed.roles, 1);
  assert.equal(res.config.spaces[0].exportSigAlg, 'ecdsa-sha256');
  assert.deepEqual(res.config.spaces[0].allowedRoles, ['EDITOR', 'VIEWER']);
  assert.equal(res.config.spaces[0].pageCommentHtml, '<p>Looks good</p>');
  assert.equal(res.config.spaces[0].themeCss, 'color: #111111');
});

test('auditWikiUi passes on example wiki dist', () => {
  const res = auditWikiUi(new URL('../examples/wiki-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
