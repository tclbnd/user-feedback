import test from 'node:test';
import assert from 'node:assert/strict';
import {
  cleanBoardingConfig,
  sanitizeHtml,
  sanitizeCss,
  isSafeHttpsUrl,
  isSafeRelativeUrl,
} from '../boardingguard.mjs';

const clean = (flight, extra = {}) => cleanBoardingConfig({
  flights: [Object.assign({ flightId: 'f1', carrier: 'CA' }, flight, extra)],
});

test('dcs webhook requires public https only', () => {
  const bad = [
    '/on-site/path', '//dcs.example.com/x', 'http://dcs.example.com/x',
    'https://localhost/x', 'https://host.local/x', 'https://host.internal/x',
    'https://127.0.0.1/x', 'https://10.0.0.5/x', 'https://192.168.1.1/x',
    'https://172.16.0.1/x', 'https://169.254.1.1/x', 'https://100.64.0.1/x',
    'https://0.0.0.0/x', 'https://224.0.0.1/x', 'https://2130706433/x',
    'https://[::1]/x', 'https://[fe80::1]/x', 'https://[fc00::1]/x',
    'https://[2001:db8::1]/x', 'https://[2002::1]/x', 'https://[2001::1]/x',
    'https://user:pass@dcs.example.com/x',
    'https://dcs.example.com/a//b', 'https://dcs.example.com/a/../b',
    'https://dcs.example.com/a%2f..%2fb', 'https://dcs.example.com/a\\b',
    'https://dcs.example.com/a%2e%2e/b',
  ];
  for (const u of bad) assert.equal(isSafeHttpsUrl(u), false, u);
  const good = [
    'https://dcs.example.com/callbacks/boarding',
    'https://api.flights.aero:8443/v2/notify',
    'https://[2606:4700:4700::1111]/hook',
    'https://dcs.example.com/path?q=1#frag',
  ];
  for (const u of good) assert.equal(isSafeHttpsUrl(u), true, u);

  const r = clean({ dcsWebhookUrl: 'http://127.0.0.1/x' });
  assert.equal(r.removed.endpoints, 1);
  assert.equal('dcsWebhookUrl' in r.config.flights[0], false);
  const r2 = clean({ dcsWebhookUrl: 'https://dcs.example.com/ok' });
  assert.equal(r2.config.flights[0].dcsWebhookUrl, 'https://dcs.example.com/ok');
});

test('boarding pass and baggage tag urls allow safe relative paths', () => {
  const ok = ['/pass/fl-1', '/tags/a/b?x=1#z', 'https://pass.example.com/t/1'];
  for (const u of ok) assert.equal(isSafeRelativeUrl(u) || isSafeHttpsUrl(u), true, u);
  const bad = ['pass/fl-1', '//evil.test/x', '/a/../etc', '/a%2f..%2fb', '/a\\b',
    '/a//b', '/a/./b', 'http://127.0.0.1/t', 'javascript:alert(1)'];
  for (const u of bad) {
    assert.equal(isSafeRelativeUrl(u), false, u);
    assert.equal(isSafeHttpsUrl(u), false, u);
  }
  const r = clean({ boardingPassUrl: '/pass/1', baggageTagUrl: '/../etc/passwd' });
  assert.equal(r.config.flights[0].boardingPassUrl, '/pass/1');
  assert.equal(r.removed.endpoints, 1);
});

test('multi-layer encoded traversal and backslashes are rejected', () => {
  const r = clean({
    boardingPassUrl: '/static/%252e%252e%252fetc',
    baggageTagUrl: '/static/..%252f..%252fsecret',
  });
  assert.equal(r.removed.endpoints, 2);
});

test('channels are normalized, deduped, invalid ones counted', () => {
  const r = clean({ allowedChannels: [' kiosk ', 'MOBILE', 'kiosk', 'SMS', null, 42] });
  assert.deepEqual(r.config.flights[0].allowedChannels, ['KIOSK', 'MOBILE']);
  assert.equal(r.removed.channels, 3);
});

test('bcbp signature algorithm whitelist', () => {
  const r = clean({ bcbpSigAlg: ' ES384 ' });
  assert.equal(r.config.flights[0].bcbpSigAlg, 'es384');
  const r2 = clean({ bcbpSigAlg: 'rs256' });
  assert.equal(r2.removed.policies, 1);
  assert.equal('bcbpSigAlg' in r2.config.flights[0], false);
  const r3 = clean({ bcbpSigAlg: 123 });
  assert.equal(r3.removed.policies, 1);
});

test('prototype pollution keys are stripped recursively', () => {
  // raw JSON makes __proto__ an ordinary own enumerable key on every level
  const input = JSON.parse(
    '{"flights":[{"flightId":"f1","carrier":"CA","__proto__":{"polluted":true},'
    + '"nested":{"constructor":{"x":1},"ok":1,"prototype":{"y":2}},'
    + '"dcsHeaders":{"__proto__":{"z":1},"X-Ok":"v"}}]}');
  const r = cleanBoardingConfig(input);
  assert.equal({}.polluted, undefined);
  assert.equal(r.removed.keys, 4);
  assert.deepEqual(r.config.flights[0].nested, { ok: 1 });
  assert.deepEqual(r.config.flights[0].dcsHeaders, { 'X-Ok': 'v' });
  assert.equal(Object.prototype.hasOwnProperty.call(r.config.flights[0], '__proto__'), false);
});

test('dcs headers: duplicates, reserved, CRLF, non-string values', () => {
  const r = clean({
    dcsHeaders: {
      'X-A': '1', 'x-a': '2',
      'X-B': 'line\r\ninjected',
      'X-C': 123,
      'X-D': 'fine',
    },
  });
  const h = r.config.flights[0].dcsHeaders;
  assert.deepEqual(Object.keys(h), ['X-D']);
  assert.equal(r.removed.headers, 4); // two case-conflicting entries + CRLF + non-string
});

test('html sanitizer strips dangerous subtrees, events, styles and entities', () => {
  const html = '<p class="gate" onclick="steal()" style="color:red">Gate <b>T3</b></p>'
    + '<script>alert(1)</script>'
    + '<img src="https://ok.example.com/a.png" onerror="x()">'
    + '<a href="/safe/anchor">ok</a><a href="javascript:alert(1)">bad</a>'
    + '<a href="#section-1.2">hash</a>'
    + '<iframe src="https://evil.test"></iframe>'
    + '<div><custom>keep text</custom></div>';
  const out = sanitizeHtml(html);
  assert.ok(!/script|iframe|onerror|onclick|style=|javascript|custom/.test(out), out);
  assert.ok(out.includes('<p class="gate">Gate <b>T3</b></p>'), out);
  assert.ok(out.includes('<img src="https://ok.example.com/a.png">'), out);
  assert.ok(out.includes('<a href="/safe/anchor">ok</a>'), out);
  assert.ok(out.includes('<a href="#section-1.2">hash</a>'), out);
  assert.ok(out.includes('keep text'), out);
});

test('html sanitizer decodes multi-layer entities and neutralizes encoded attacks', () => {
  const out = sanitizeHtml('&lt;script&gt;alert(1)&lt;/script&gt;');
  assert.ok(!out.includes('<script>'), out);
  // encoded angle brackets decode to a real, whitelisted <b> element (safe to keep)
  const out2 = sanitizeHtml('<p>&#x3c;b&#x3e;hi&#x3c;/b&#x3e;</p>');
  assert.equal(out2, '<p><b>hi</b></p>', out2);
  // encoded javascript: URI is decoded and rejected by the endpoint check
  const out3 = sanitizeHtml('<a href="&#106;avascript:alert(1)">x</a>');
  assert.ok(!/href=/.test(out3), out3);
  const out4 = sanitizeHtml('<!-- comment --><p>visible</p>');
  assert.equal(out4, '<p>visible</p>');
  const out5 = sanitizeHtml('<![CDATA[<evil>]]><p>v</p>');
  assert.equal(out5, '<p>v</p>');
});

test('css sanitizer keeps safe declarations and removes dangerous constructs', () => {
  const css = 'color: #111827; /* drop me */ background: url(https://evil.test/x.png);'
    + ' behavior: url(x.htc); -moz-binding: url(y.xml);'
    + ' @import "z.css"; width: 100px; expression(alert(1));'
    + ' background: \\65 \\78\\70ression(evil);'
    + ' margin: 0 auto';
  const out = sanitizeCss(css);
  assert.ok(!/url|expression|behavior|binding|import|\/\*/i.test(out), out);
  assert.ok(out.includes('color: #111827'), out);
  assert.ok(out.includes('width: 100px'), out);
  assert.ok(out.includes('margin: 0 auto'), out);
});

test('duplicate gates normalized per carrier and reported', () => {
  const r = cleanBoardingConfig({
    flights: [
      { flightId: 'f1', carrier: 'CA', gateCode: 'T3  A12' },
      { flightId: 'f2', carrier: 'CA', gateCode: 't3-a12' },
      { flightId: 'f3', carrier: 'CA', gateCode: 'T3--A12' },
      { flightId: 'f4', carrier: 'MU', gateCode: 'T3-A12' },
    ],
  });
  assert.deepEqual(r.duplicate_gates, [
    { carrier: 'CA', gateCode: 'T3-A12', flightIds: ['f1', 'f2', 'f3'] },
  ]);
});

test('transfer link cycles are detected, rotated and sorted', () => {
  const r = cleanBoardingConfig({
    flights: [
      { flightId: 'f1', carrier: 'CA', transferLinks: [['C', 'A'], ['A', 'B'], ['B', 'C']] },
      { flightId: 'f2', carrier: 'CA', transferLinks: [['X', 'Y'], ['Y', 'X']] },
      { flightId: 'f3', carrier: 'MU', transferLinks: [{ from: 'P', to: 'Q' }, { from: 'Q', to: 'P' }] },
      { flightId: 'f4', carrier: 'CA', transferLinks: [['A', 'Z']] },
    ],
  });
  assert.deepEqual(r.transfer_cycles, [
    { carrier: 'CA', cycle: ['A', 'B', 'C'] },
    { carrier: 'CA', cycle: ['X', 'Y'] },
    { carrier: 'MU', cycle: ['P', 'Q'] },
  ]);
});
