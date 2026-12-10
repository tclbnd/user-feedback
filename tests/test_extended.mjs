import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { cleanBallastPolicies, auditVesselDist } from '../shipguard.mjs';

const vlq = (n) => {
  let v = n < 0 ? -n * 2 + 1 : n * 2;
  let s = '';
  const B = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  do {
    let d = v & 31;
    v >>>= 5;
    if (v > 0) d |= 32;
    s += B[d];
  } while (v > 0);
  return s;
};
const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
const sha = (data, alg = 'sha256') => alg + '-' + createHash(alg).update(data).digest('base64');

test('endpoint classification by role', () => {
  const res = cleanBallastPolicies({
    policies: [{
      id: 'p',
      pscReportUrl: '/relative/report',
      ballastLogUrl: 'https://192.168.0.1/r',
      portRuleUrl: '/good/%252e%252e/x',
    }],
  });
  const p = res.config.policies[0];
  assert.equal(p.pscReportUrl, undefined);
  assert.equal(p.ballastLogUrl, undefined);
  assert.equal(p.portRuleUrl, undefined);
  assert.equal(res.removed.addresses, 3);

  const ok = cleanBallastPolicies({
    policies: [{
      id: 'q',
      pscReportUrl: 'HTTPS://PSC.Example.com/r',
      ballastLogUrl: '/ports/rules',
      portRuleUrl: 'https://[2001:4860:4860::8888]/r',
    }],
  });
  assert.equal(ok.config.policies[0].pscReportUrl, 'HTTPS://PSC.Example.com/r');
  assert.equal(ok.config.policies[0].ballastLogUrl, '/ports/rules');
  assert.equal(ok.config.policies[0].portRuleUrl, 'https://[2001:4860:4860::8888]/r');
  assert.equal(ok.removed.addresses, 0);
});

test('modes, imo standard, headers, proto keys', () => {
  const input = JSON.parse('{"policies":[{"id":"x","fleetCode":"f",' +
    '"treatmentModes":[" uv_filter ","RECEPTION","bad","EXEMPT","UV_FILTER"],' +
    '"imoStandard":" D2-DISCHARGE ", "maritimeHeaders":{"X-A":"1","x-a":"2","X-B":"a\\u0000b","X-C":"v"},' +
    '"__proto__":{"z":1},"nested":{"constructor":{"y":1}}}]}');
  const res = cleanBallastPolicies(input);
  const p = res.config.policies[0];
  assert.deepEqual(p.treatmentModes, ['UV_FILTER', 'RECEPTION', 'EXEMPT']);
  assert.equal(p.imoStandard, 'd2-discharge');
  assert.deepEqual(p.maritimeHeaders, { 'X-C': 'v' });
  assert.equal(Object.hasOwn(p, '__proto__'), false);
  assert.deepEqual(p.nested, {});
  assert.equal(res.removed.modes, 1);
  assert.equal(res.removed.headers, 3);
  assert.equal(res.removed.keys, 2);
  assert.equal(({}).z, undefined);
});

test('html and css sanitization', () => {
  const res = cleanBallastPolicies({
    policies: [{
      id: 'x',
      pscHintHtml: '&#x3c;script&#x3e;x()&#x3c;/script&#x3e;<p class="a" onclick="e">ok</p>',
      bridgeSheetCss: 'color: red; behavior: url(x); width: expression(alert(1))',
    }],
  });
  const p = res.config.policies[0];
  assert.equal(p.pscHintHtml, '<p class="a">ok</p>');
  assert.equal(p.bridgeSheetCss, 'color: red');
});

test('fleet duplicates and voyage cycles', () => {
  const res = cleanBallastPolicies({
    policies: [
      {
        id: 'a', fleetCode: 'f1',
        vessels: [{ imoNumber: ' imo  9812345 ' }],
        nextPorts: [{ from: 'B', to: 'C' }, { from: 'C', to: 'B' }],
      },
      { id: 'b', fleetCode: 'f1', vessels: [{ imoNumber: 'IMO-9812345' }] },
    ],
  });
  assert.deepEqual(res.duplicate_vessels, [
    { fleetCode: 'f1', imoNumber: 'IMO-9812345', policies: ['a', 'b'] },
  ]);
  assert.deepEqual(res.voyage_cycles, [{ fleetCode: 'f1', cycle: ['B', 'C', 'B'] }]);
});

test('audit recursively validates, isolates sri, cycles, credentials', () => {
  const root = 't-auth-test-dist';
  rmSync(root, { recursive: true, force: true });
  const w = (p, s) => writeFileSync(root + '/' + p, s);
  mkdirSync(root + '/s/parts', { recursive: true });

  const tok = 'SHIP_PASS_' + 'A'.repeat(16);
  const srcText = 'x = "' + tok + '";';
  const mappings = 'AAAA,' + vlq(5) + 'AA' + vlq(5);
  const map = { version: 3, sources: ['src/app.ts'], sourcesContent: [srcText], names: [], mappings };
  const gen = 'const k = "' + tok + '";\n//# sourceMappingURL=data:application/json;charset=utf-8;base64,' + b64(JSON.stringify(map));

  w('s/parts/a.mjs', 'export const a = 1;');
  w('s/parts/b.mjs', 'import "./c.mjs";');
  w('s/parts/c.mjs', 'import "./b.mjs";');
  w('s/parts/app.mjs', gen);
  w('s/parts/app.mjs.map', '{}');

  const aBody = 'export const a = 1;';
  const chunks = {
    a: { file: 'parts/a.mjs', integrity: sha(aBody, 'sha384') + ' ' + sha(aBody, 'sha256'), imports: [] },
    b: { file: 'parts/b.mjs', integrity: sha('import "./c.mjs";'), imports: ['parts/c.mjs'] },
    c: { file: 'parts/c.mjs', integrity: sha('import "./b.mjs";'), imports: ['parts/b.mjs'] },
    app: { file: 'parts/app.mjs', integrity: sha(gen), imports: [] },
    missing: { file: 'parts/ghost.mjs', integrity: 'sha256-AAAA' },
  };
  w('s/vessel-app-manifest.json', JSON.stringify({ chunks }));

  const res = auditVesselDist(root);
  assert.deepEqual(res.broken_refs, [{ chunk: 'missing', path: 'parts/ghost.mjs' }]);
  assert.deepEqual(res.sri_issues, []);
  assert.deepEqual(res.orphan_assets, []);
  assert.deepEqual(res.module_cycles, [['b', 'c', 'b']]);
  assert.equal(res.credential_locations.length, 1);
  assert.equal(res.credential_locations[0].source, 'src/app.ts');
  assert.equal(res.credential_locations[0].line, 1);
  assert.equal(res.credential_locations[0].confirmed, true);
  rmSync(root, { recursive: true, force: true });
});
