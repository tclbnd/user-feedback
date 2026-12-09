import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanGridConfig, auditGridUi } from '../gridguard.mjs';

test('cleanGridConfig checks endpoints, modes, and board html', () => {
  const res = cleanGridConfig({
    stations: [
      {
        stationId: 'st-1',
        zone: 'east',
        feederCode: 'FD-01',
        dispatchHookUrl: 'https://ems.example.com/cmd',
        topologyViewUrl: '/topo/st-1',
        curveReportUrl: 'http://127.0.0.1/curve',
        cmdSigAlg: 'SM2-SM3',
        dispatchModes: [' island ', 'STANDBY', 'ISLAND', 'OVERRIDE'],
        alarmBoardHtml: '<p>Grid stable</p><script>x()</script>',
        boardCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.endpoints, 1);
  assert.equal(res.removed.modes, 1);
  assert.equal(res.config.stations[0].cmdSigAlg, 'sm2-sm3');
  assert.deepEqual(res.config.stations[0].dispatchModes, ['ISLAND', 'STANDBY']);
  assert.equal(res.config.stations[0].alarmBoardHtml, '<p>Grid stable</p>');
  assert.equal(res.config.stations[0].boardCss, 'color: #111111');
});

test('auditGridUi passes on example grid dist', () => {
  const res = auditGridUi(new URL('../examples/grid-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
