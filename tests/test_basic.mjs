import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanRooms, auditSdk } from '../liveguard.mjs';

test('cleanRooms keeps safe wss ingest and strips unsafe webhook', () => {
  const res = cleanRooms({
    rooms: [
      {
        id: 'room-1',
        region: 'cn-east',
        ingestUrl: 'wss://live.example.com/push/r1',
        webhookUrl: 'http://127.0.0.1/cb',
        tokenAlg: 'ES256',
        corsOrigins: ['HTTPS://studio.example.com:443', 'http://evil.test'],
        noticeHtml: '<p>Welcome</p><script>x()</script>',
        overlayCss: 'color: #ffffff; behavior: url(x.htc)',
        streams: [{ streamKeyAlias: 'Main-1' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.origins, 1);
  assert.equal(res.config.rooms[0].tokenAlg, 'es256');
  assert.deepEqual(res.config.rooms[0].corsOrigins, ['https://studio.example.com']);
  assert.equal(res.config.rooms[0].noticeHtml, '<p>Welcome</p>');
  assert.equal(res.config.rooms[0].overlayCss, 'color: #ffffff');
});

test('auditSdk passes on example sdk dist', () => {
  const res = auditSdk(new URL('../examples/sdk-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
