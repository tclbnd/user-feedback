import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { cleanBoardingConfig, auditKioskUi, benchmark } from '../boardingguard.mjs';

const TMP_BASE = process.env.BOARDINGGUARD_TMP || join(process.cwd(), '.test-tmp');
mkdirSync(TMP_BASE, { recursive: true });

const HTML = '<p class="gate">Gate <b>T3-A12</b></p><a href="/pass/x">open</a>'
  + '<img src="https://img.example.com/a.png"><script>bad()</script>';
const CSS = 'color: #111827; margin: 0 auto; behavior: url(x.htc); width: 120px';

function buildFixtures() {
  const cfgRoot = mkdtempSync(join(TMP_BASE, 'flights-'));
  const distRoot = mkdtempSync(join(TMP_BASE, 'kiosk-'));
  const flights = [];
  for (let i = 0; i < 4000; i++) {
    const carrier = ['CA', 'MU', 'CZ', 'HU'][i % 4];
    flights.push({
      flightId: `fl-${i}`,
      carrier,
      gateCode: `T${1 + (i % 5)}-A${10 + (i % 40)}`,
      dcsWebhookUrl: i % 7 === 0 ? 'http://127.0.0.1/bad' : 'https://dcs.example.com/notify',
      boardingPassUrl: i % 11 === 0 ? '/../etc/passwd' : `/pass/fl-${i}`,
      baggageTagUrl: 'https://pass.example.com/tags/x',
      bcbpSigAlg: i % 13 === 0 ? 'rs256' : 'es256',
      allowedChannels: ['kiosk', 'MOBILE', 'SMS', ' WEB '],
      dcsHeaders: i % 3 === 0
        ? { 'X-A': '1', 'x-a': '2', 'X-Good': 'v' }
        : { 'X-Carrier': carrier },
      meta: i % 5 === 0 ? { constructor: { evil: 1 }, prototype: { x: 1 }, ok: true } : { ok: true },
      boardingNoticeHtml: HTML,
      gateAlertHtml: HTML,
      passCardCss: CSS,
      transferLinks: i % 9 === 0
        ? [['A', 'B'], ['B', 'C'], ['C', 'A']]
        : [['A', 'B']],
    });
  }
  const cfgPath = join(cfgRoot, 'flights.json');
  writeFileSync(cfgPath, JSON.stringify({ flights }));

  const bundles = {};
  const files = {};
  for (let b = 0; b < 40; b++) {
    const id = `bundle-${b}`;
    const dir = `deep/part-${b}`;
    const entry = `${dir}/app.mjs`;
    const dep = b > 0 ? `deep/part-${b - 1}/app.mjs` : null;
    const body = `export const v${b} = ${b};\nconst k = 'DCS_KEY_${'A'.repeat(16)}${b}';\n`
      + `//# sourceMappingURL=app.mjs.map\n`;
    const src = `export const v${b} = ${b}; // original\nconst k = 'DCS_KEY_${'A'.repeat(16)}${b}';\n`;
    const map = {
      version: 3,
      sources: [`../src/part-${b}.js`],
      sourcesContent: [src],
      mappings: 'AAAA',
    };
    files[entry] = body;
    files[`${dir}/app.mjs.map`] = JSON.stringify(map);
    files[`${dir}/unused-${b}.txt`] = 'orphan';
    bundles[id] = {
      entry,
      sri: `sha256-${createHash('sha256').update(body).digest('base64')}`,
      deps: dep ? [dep] : [],
      assets: [],
    };
  }
  for (const [rel, content] of Object.entries(files)) {
    mkdirSync(join(distRoot, join(rel, '..')), { recursive: true });
    writeFileSync(join(distRoot, rel), content);
  }
  writeFileSync(join(distRoot, 'kiosk-ui-manifest.json'), JSON.stringify({ bundles }));
  return { cfgPath, distRoot, cfgRoot };
}

test('4000 flights and 40 shards finish within 0.35s and under 128 MiB', () => {
  const fx = buildFixtures();
  try {
    const r = benchmark(fx.cfgPath, fx.distRoot);
    assert.equal(r.flights, 4000);
    assert.ok(r.removed.endpoints > 0);
    assert.ok(r.removed.channels > 0);
    assert.ok(r.removed.policies > 0);
    assert.ok(r.removed.headers > 0);
    assert.ok(r.removed.keys > 0);
    assert.ok(r.duplicate_gates > 0);
    assert.ok(r.transfer_cycles > 0);
    assert.ok(r.orphan_assets === 40);
    assert.ok(r.credentials === 40);
    assert.ok(r.seconds <= 0.35, `seconds=${r.seconds}`);
    assert.ok(r.rss_bytes <= 128 * 1024 * 1024, `rss=${r.rss_bytes}`);
  } finally {
    rmSync(fx.cfgRoot, { recursive: true, force: true });
    rmSync(fx.distRoot, { recursive: true, force: true });
  }
});

test('cleaner is allocation-bounded: repeated runs produce identical counters', () => {
  const fx = buildFixtures();
  try {
    const src = JSON.parse(readFileSync(fx.cfgPath, 'utf8'));
    const first = cleanBoardingConfig(src);
    for (let k = 0; k < 5; k++) {
      const again = cleanBoardingConfig(src);
      assert.deepEqual(again.removed, first.removed);
      assert.equal(again.duplicate_gates.length, first.duplicate_gates.length);
      assert.equal(again.transfer_cycles.length, first.transfer_cycles.length);
    }
    const audit = auditKioskUi(fx.distRoot);
    assert.equal(audit.ok, true);
  } finally {
    rmSync(fx.cfgRoot, { recursive: true, force: true });
    rmSync(fx.distRoot, { recursive: true, force: true });
  }
});
