import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { cleanVertiports, auditVertiportDist } from '../vertiguard.mjs';

test('cleanVertiports validates clearance url, pad classes, and airspace html', () => {
  const res = cleanVertiports({
    vertiports: [
      {
        id: 'vp-1',
        citySector: 'south-bay',
        utmClearanceUrl: 'https://utm.skygrid-logistics.example/clearance',
        corridorMapUrl: '/corridors/south-bay',
        padNoticeUrl: 'http://127.0.0.1/notice',
        linkProto: '5G-A-UTM',
        padClasses: [' rooftop ', 'HUB_CARGO', 'ROOFTOP', ''],
        airspaceTipHtml: '<p>Clear sky</p><script>x()</script>',
        padPanelCss: 'color: #1e293b; behavior: url(x.htc)',
        pads: [{ padCode: 'PAD-SB-01' }],
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.classes, 1);
  assert.equal(res.config.vertiports[0].linkProto, '5g-a-utm');
  assert.deepEqual(res.config.vertiports[0].padClasses, ['ROOFTOP', 'HUB_CARGO']);
  assert.equal(res.config.vertiports[0].airspaceTipHtml, '<p>Clear sky</p>');
  assert.equal(res.config.vertiports[0].padPanelCss, 'color: #1e293b');
});

test('auditVertiportDist passes on example vertiport ui dist', () => {
  const res = auditVertiportDist(fileURLToPath(new URL('../examples/vertiport-ui-dist', import.meta.url)));
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
