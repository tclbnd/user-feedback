import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanWaybillConfig, auditDispatchUi } from '../coldguard.mjs';

test('cleanWaybillConfig checks endpoints, zones, and note html', () => {
  const res = cleanWaybillConfig({
    waybills: [
      {
        waybillId: 'wb-1',
        depot: 'hub-sh',
        lotCode: 'LOT-01',
        telemetryHookUrl: 'https://cold.example.com/hook',
        receiptViewUrl: '/receipts/wb-1',
        tempReportUrl: 'http://127.0.0.1/temp',
        sealSigAlg: 'ES256',
        tempZones: [' frozen ', 'CHILLED', 'FROZEN', 'HOT'],
        dispatchNoteHtml: '<p>Keep at -18C</p><script>x()</script>',
        labelCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.zones, 1);
  assert.equal(res.config.waybills[0].sealSigAlg, 'es256');
  assert.deepEqual(res.config.waybills[0].tempZones, ['FROZEN', 'CHILLED']);
  assert.equal(res.config.waybills[0].dispatchNoteHtml, '<p>Keep at -18C</p>');
  assert.equal(res.config.waybills[0].labelCss, 'color: #111111');
});

test('auditDispatchUi passes on example cold dist', () => {
  const res = auditDispatchUi(new URL('../examples/cold-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
