import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cleanCatalogue, isSafeUrl } from '../castshield.mjs';

test('isSafeUrl accepts public hosts and blocks internal / odd spellings', () => {
  const good = [
    'https://audio.example.com/morning/0001.mp3',
    'https://8.8.8.8/x',
    'https://134744072/x',
    'https://[2606:4700:4700::1111]/a',
    'https://example.com:443/p',
  ];
  for (const url of good) assert.equal(isSafeUrl(url), true, url);

  const bad = [
    'http://example.com/x',
    '//example.com/x',
    'https://127.0.0.1/x',
    'https://2130706433/x',
    'https://0x7f000001/x',
    'https://10.0.0.5/x',
    'https://192.168.1.1/x',
    'https://169.254.1.1/x',
    'https://[::1]/x',
    'https://[fc00::1]/x',
    'https://[::ffff:127.0.0.1]/x',
    'https://[2001:db8::1]/x',
    'https://host.local/x',
    'https://intranet/x',
    'https://example.com./x',
    'https://user:p@host.com/x',
    'https://@host.com/x',
    'https://host.com:8443/x',
    'https://host.com/a/%2e%2e/b',
    'https://host.com/a/..%2f/b',
    'https://host.com/a\\b',
    'https://host.com/a b',
  ];
  for (const url of bad) assert.equal(isSafeUrl(url), false, url);
});

test('cleanCatalogue removes prototype-pollution keys recursively', () => {
  const value = {
    __proto__: { evil: 1 },
    nested: { constructor: { x: 1 }, ok: 'kept' },
    list: [{ prototype: 1, keep: 2 }],
  };
  const result = cleanCatalogue(value);
  assert.equal(Object.hasOwn(result.config, '__proto__'), false);
  assert.equal(Object.hasOwn(result.config.nested, 'constructor'), false);
  assert.equal(result.config.nested.ok, 'kept');
  assert.equal(Object.hasOwn(result.config.list[0], 'prototype'), false);
  assert.equal(result.config.list[0].keep, 2);
  assert.equal(result.dropped.keys, 3);
});

test('cleanCatalogue counts dropped url keys at every level', () => {
  const value = {
    feedUrl: 'https://ok.example.com/x',
    audioUrl: 'http://insecure.example.com/x',
    deep: { coverUrl: 'https://127.0.0.1/x', note: 'plain' },
  };
  const result = cleanCatalogue(value);
  assert.equal(result.config.feedUrl, 'https://ok.example.com/x');
  assert.equal(Object.hasOwn(result.config, 'audioUrl'), false);
  assert.equal(Object.hasOwn(result.config.deep, 'coverUrl'), false);
  assert.equal(result.config.deep.note, 'plain');
  assert.equal(result.dropped.urls, 2);
});

test('sanitizes notesHtml: strips scripts, comments, bad attributes and links', () => {
  const value = {
    notesHtml:
      '<p class="ok" onclick="evil()">Hi</p>' +
      '<script>alert(1)</script>' +
      '<!-- secret --!>' +
      '<a href="javascript:alert(1)">bad</a>' +
      '<a href="&#106;avascript:alert(1)">enc</a>' +
      '<a href="https://ok.example.com/x">good</a>' +
      '<a href="#section">anchor</a>' +
      '<div>text kept</div>',
  };
  const out = cleanCatalogue({ value }).config.value.notesHtml;
  assert.ok(out.includes('<p class="ok">Hi</p>'));
  assert.ok(!out.includes('script'));
  assert.ok(!out.includes('secret'));
  assert.ok(!out.includes('onclick'));
  assert.ok(!out.includes('javascript'));
  assert.ok(out.includes('<a href="https://ok.example.com/x">good</a>'));
  assert.ok(out.includes('<a href="#section">anchor</a>'));
  assert.ok(out.includes('text kept'));
  assert.ok(!out.includes('<div'));
});

test('notesHtml output is idempotent', () => {
  const src = '<p>A &amp; B <b>bold</b><script>x</script></p>';
  const once = cleanCatalogue({ s: src }).config.s;
  const twice = cleanCatalogue({ s: once }).config.s;
  assert.equal(once, twice);
});

test('sanitizes themeCss with allowlist, comments and escapes', () => {
  const r = cleanCatalogue({
    themeCss:
      '/* c */accent-color:teal;color:red;opacity:0.9;' +
      'letter-spacing:20px;ACCENT-COLOR:\\76\\69\\6f\\6c\\65\\74',
  }).config.themeCss;
  assert.equal(r, 'accent-color:violet;opacity:0.9');
});

test('playerHeaders lowercases, dedupes casings and drops forbidden names', () => {
  const result = cleanCatalogue({
    playerHeaders: {
      'X-Listener-Region': 'north',
      'x-listener-region': 'south',
      Cookie: 'sid=1',
      'X-Forwarded-For': '1.2.3.4',
      'Accept-Language': 'zh-CN',
    },
  });
  assert.deepEqual(result.config.playerHeaders, {
    'accept-language': 'zh-CN',
  });
  // four removed entries: the duplicated pair counts twice, two forbidden once
  assert.equal(result.dropped.headers, 4);
});

test('cleanCatalogue throws on non-object top level', () => {
  assert.throws(() => cleanCatalogue(null));
  assert.throws(() => cleanCatalogue([1, 2, 3]));
  assert.throws(() => cleanCatalogue('nope'));
});
