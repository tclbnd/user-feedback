import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { JsonParser } from '../src/json.mjs';
import { SseParser } from '../src/sse.mjs';
import { Stats } from '../src/stats.mjs';
import { FNV_INIT, fnvString, fnvHex } from '../src/fnv.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'streamjson.mjs');

function run(args) {
  return spawnSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8' });
}

function parseNdjson(buf, sizes, maxDepth = 64, resumeAt = -1) {
  const stats = new Stats();
  let p = new JsonParser({ maxDepth, multi: true, stats });
  const feed = (data, limit) => {
    let pos = 0;
    let ci = 0;
    while (pos < data.length) {
      let size = sizes[ci % sizes.length];
      ci++;
      if (pos + size > data.length) size = data.length - pos;
      if (limit >= 0 && pos + size > limit) size = limit - pos;
      if (size <= 0) break;
      if (size === 1) p.writeByte(data[pos]);
      else p.writeBytes(data.subarray(pos, pos + size));
      pos += size;
    }
  };
  if (resumeAt >= 0) {
    const cut = Math.min(resumeAt, buf.length);
    feed(buf.subarray(0, cut), -1);
    p = JsonParser.restore(JSON.parse(JSON.stringify(p.snapshot())), stats);
    feed(buf.subarray(cut), -1);
  } else {
    feed(buf, -1);
  }
  p.end();
  return {
    frames: stats.frames,
    events: stats.events,
    strings: stats.strings,
    numbers: stats.numbers,
    objects: stats.objects,
    arrays: stats.arrays,
    max_depth_seen: stats.maxDepthSeen,
    checksum: stats.checksum(),
  };
}

function rejectsJson(text, maxDepth = 64) {
  try {
    const p = new JsonParser({ maxDepth, multi: false, stats: new Stats() });
    p.writeString(text);
    p.end();
    return false;
  } catch {
    return true;
  }
}

test('multibyte fragments and composite line endings are invariant', () => {
  const buf = Buffer.from(
    'data: {"t":"中\\uD83D\\uDE00文","v":-1.25e10}\r\n\r\n' +
      'data: {"t":"尾"}\r\n\r\n' +
      'data: [DONE]\r\n\r\n',
    'utf8'
  );
  for (const sizes of [[1], [2], [3, 5, 7], [17], [buf.length]]) {
    const stats = new Stats();
    const p = new SseParser({ stats });
    let pos = 0;
    let ci = 0;
    while (pos < buf.length) {
      let size = sizes[ci % sizes.length];
      ci++;
      if (pos + size > buf.length) size = buf.length - pos;
      if (size === 1) p.writeByte(buf[pos]);
      else p.writeBytes(buf.subarray(pos, pos + size));
      pos += size;
    }
    p.end();
    assert.equal(stats.frames, 2);
    assert.equal(p.done, true);
  }
});

test('adjacent JSON objects without whitespace', () => {
  const r = parseNdjson(Buffer.from('{"a":1}{"b":[2,3]}[4]', 'utf8'), [1]);
  assert.equal(r.frames, 3);
});

test('strict number grammar', () => {
  for (const bad of ['01', '-01', '-', '1.', '.5', '1e', '1e+', '+1', '0x10']) {
    assert.equal(rejectsJson(bad), true, 'should reject ' + bad);
  }
  for (const good of ['0', '-0', '1.5', '1e10', '1E-3', '-12.5e+4']) {
    assert.equal(rejectsJson(good), false, 'should accept ' + good);
  }
});

test('duplicate keys, depth, escapes and control chars', () => {
  assert.equal(rejectsJson('{"a":1,"a":2}'), true);
  assert.equal(rejectsJson('{"a":{"x":1},"b":{"x":2}}'), false);
  assert.equal(rejectsJson('['.repeat(65) + ']'.repeat(65)), true);
  assert.equal(rejectsJson('['.repeat(64) + ']'.repeat(64)), false);
  assert.equal(rejectsJson('{"x":"\\q"}'), true);
  assert.equal(rejectsJson('{"x":"a\u0001b"}'), true);
  assert.equal(rejectsJson('{"x":"\\uD800"}'), true);
  assert.equal(rejectsJson('{"x":"\\uDC00"}'), true);
  assert.equal(rejectsJson('{"x":"\\uD83D\\uDE00"}'), false);
});

test('strict utf8 rejects malformed encodings', () => {
  const bad = [
    [0xc0, 0xaf],
    [0xe0, 0x80, 0xaf],
    [0xf0, 0x80, 0x80, 0xaf],
    [0xed, 0xa0, 0x80],
    [0xf4, 0x90, 0x80, 0x80],
    [0x80],
    [0xff],
  ];
  for (const bytes of bad) {
    try {
      const p = new JsonParser({ multi: true, stats: new Stats() });
      p.writeBytes(Buffer.from([0x22, ...bytes, 0x22]));
      p.end();
      assert.fail('should reject ' + bytes);
    } catch {
      /* expected */
    }
  }
});

test('resume at every byte offset equals whole parse', () => {
  const text = '{"a":"中\\uD83D\\uDE00","n":[1,2.5,-3e2],"s":{"k":true,"z":null}}\r\n{"b":"尾"}';
  const buf = Buffer.from(text, 'utf8');
  const whole = parseNdjson(buf, [1]);
  for (let at = 0; at <= buf.length; at++) {
    const r = parseNdjson(buf, [3, 7], 64, at);
    assert.deepEqual(r, whole, 'resume at ' + at);
  }
});

function parseSse(buf, sizes, resumeAt = -1) {
  const stats = new Stats();
  let p = new SseParser({ stats });
  const feed = (data) => {
    let pos = 0;
    let ci = 0;
    while (pos < data.length) {
      let size = sizes[ci % sizes.length];
      ci++;
      if (pos + size > data.length) size = data.length - pos;
      if (size === 1) p.writeByte(data[pos]);
      else p.writeBytes(data.subarray(pos, pos + size));
      pos += size;
    }
  };
  if (resumeAt >= 0) {
    const cut = Math.min(resumeAt, buf.length);
    feed(buf.subarray(0, cut));
    p = SseParser.restore(JSON.parse(JSON.stringify(p.snapshot())), stats);
    feed(buf.subarray(cut));
  } else {
    feed(buf);
  }
  p.end();
  return {
    frames: stats.frames,
    events: stats.events,
    strings: stats.strings,
    numbers: stats.numbers,
    objects: stats.objects,
    arrays: stats.arrays,
    max_depth_seen: stats.maxDepthSeen,
    done: p.done,
    checksum: stats.checksum(),
  };
}

test('sse multi-line data, comments, unknown fields and trailing done', () => {
  // Two data lines joined by '\n'; comment and unknown field ignored; no
  // blank line before EOF so the [DONE] event is dispatched at EOF.
  const buf = Buffer.from(
    'data: {"a":1}\ndata: extra\n\n' + // invalid JSON (a plus extra) -> should fail
    'data: [DONE]',
    'utf8'
  );
  const stats = new Stats();
  const p = new SseParser({ stats });
  assert.throws(() => {
    p.writeBytes(buf);
    p.end();
  });

  const ok = Buffer.from(
    'retry: 100\n: ping\ndata: {"a":1}\n\ndata: {"b":2}\n\ndata: [DONE]',
    'utf8'
  );
  const s2 = new Stats();
  const p2 = new SseParser({ stats: s2 });
  p2.writeBytes(ok);
  p2.end();
  assert.equal(s2.frames, 2);
  assert.equal(p2.done, true);
});

test('sse resume at every byte offset equals whole parse', () => {
  const text =
    'data: {"a":"中\\uD83D\\uDE00","n":[1,2.5,-3e2]}\r\n\r\n' +
    'event: x\r\nid: 7\r\n: comment\r\ndata: {"b":"尾"}\r\n\r\n' +
    'data: [DONE]\r\n\r\n';
  const buf = Buffer.from(text, 'utf8');
  const whole = parseSse(buf, [1]);
  assert.equal(whole.frames, 2);
  assert.equal(whole.done, true);
  for (let at = 0; at <= buf.length; at++) {
    const r = parseSse(buf, [2, 3, 5], at);
    assert.deepEqual(r, whole, 'sse resume at ' + at);
  }
});

test('cli parses sse and ndjson with chunk sizes and resume', () => {
  const td = fs.mkdtempSync(path.join(ROOT, '.tmp-eng-'));
  try {
    const sseFile = path.join(td, 'a.sse');
    fs.writeFileSync(sseFile, 'data: {"x":"中"}\n\ndata: [DONE]\n\n', 'utf8');
    const r = run(['parse-sse', sseFile, '--chunk-sizes', '1,3,7', '--resume-at', '5']);
    assert.equal(r.status, 0, r.stdout + r.stderr);
    const j = JSON.parse(r.stdout.trim());
    assert.equal(j.ok, true);
    assert.equal(j.frames, 1);
    assert.equal(j.done, true);
    assert.equal(j.resumed, true);
    assert.match(j.checksum, /^[0-9a-f]{16}$/);

    const ndFile = path.join(td, 'a.ndjson');
    fs.writeFileSync(ndFile, '{"a":1}{"b":2}\n{"c":3}', 'utf8');
    const r2 = run(['parse-ndjson', ndFile, '--chunk-sizes', '1']);
    assert.equal(r2.status, 0);
    assert.equal(JSON.parse(r2.stdout.trim()).frames, 3);

    for (const badArgs of [
      ['parse-sse'],
      ['parse-sse', sseFile, '--max-depth', '0'],
      ['parse-sse', sseFile, '--max-depth', '513'],
      ['parse-sse', sseFile, '--chunk-sizes', '0'],
      ['parse-sse', sseFile, '--chunk-sizes', '1,,3'],
      ['parse-sse', sseFile, '--resume-at', '-1'],
      ['parse-sse', path.join(td, 'missing'), 'extra'],
      ['parse-sse', sseFile, '--bogus', '1'],
    ]) {
      const rb = run(badArgs);
      assert.equal(rb.status, 1, 'args ' + badArgs.join(' '));
      assert.deepEqual(JSON.parse(rb.stdout.trim()), { ok: false, error: 'INVALID' });
    }
  } finally {
    try { fs.rmSync(td, { recursive: true, force: true }); } catch { /* best-effort cleanup */ }
  }
});

test('fnv-1a 64-bit matches reference vectors', () => {
  const h = (s) => {
    const st = FNV_INIT.slice();
    fnvString(st, s);
    return fnvHex(st);
  };
  assert.equal(h(''), 'cbf29ce484222325');
  assert.equal(h('a'), 'af63dc4c8601ec8c');
  assert.equal(h('foobar'), '85944171f73967e8');
});

test('bench meets quality targets', () => {
  const r = run(['bench']);
  assert.equal(r.status, 0, r.stdout + r.stderr);
  const j = JSON.parse(r.stdout.trim());
  assert.equal(j.ok, true);
  assert.equal(j.frames, 1500);
  assert.equal(j.invariance_ok, true);
  assert.equal(j.resume_ok, true);
  assert.equal(j.rejected_malformed, 12);
  assert.ok(j.seconds <= 0.45);
  assert.ok(j.peak_rss_bytes <= 128 * 1024 * 1024);
});
