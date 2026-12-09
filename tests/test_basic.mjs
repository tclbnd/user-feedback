import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanRollout, auditBundle } from '../otaguard.mjs';

test('cleanRollout strips unsafe address and retains safe https endpoint', () => {
  const res = cleanRollout({
    channels: [
      {
        id: 'stable',
        fleet: 'sensor-a',
        mirrorUrl: 'https://ota.example.com/fw/v1.bin',
        telemetryUrl: 'http://127.0.0.1/metrics',
        signatureAlg: 'ED25519',
        releaseNotesHtml: '<p>Ready</p><script>alert(1)</script>',
        bannerCss: 'color: #123456; behavior: url(x.htc)',
        releases: [{ buildTag: 'v1.0.0' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.config.channels[0].signatureAlg, 'ed25519');
  assert.equal(res.config.channels[0].releaseNotesHtml, '<p>Ready</p>');
  assert.equal(res.config.channels[0].bannerCss, 'color: #123456');
});

test('auditBundle runs cleanly on example console dist', () => {
  const res = auditBundle(new URL('../examples/console-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
