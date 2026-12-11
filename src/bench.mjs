import { SseParser } from './sse.mjs';
import { JsonParser } from './json.mjs';
import { Stats } from './stats.mjs';

// Deterministic generator for a multibyte SSE stream of nested tool-call
// events. Each frame carries CJK text, escaped newlines, surrogate-pair
// emoji, composite line breaks, long floats and nested tool_calls arrays.
export function buildStream(count) {
  const parts = [];
  for (let i = 0; i < count; i++) {
    const obj =
      '{"id":' + i +
      ',"model":"网关-\\u6a21\\u578b",' +
      '"delta":{"content":"转义\\n换行\\t制表 \\uD83D\\uDE00 中文","tool_calls":[' +
      '{"index":0,"id":"call_' + i + '","type":"function","function":' +
      '{"name":"fn_' + i + '","arguments":"{\\"a\\":1.5,\\"b\\":[1,2,3],\\"c\\":\\"值\\"}"}}]},' +
      '"usage":{"prompt":' + i + '.123456789012,' +
      '"completion":' + (i + 1) + '.5' + '}' + '}';
    parts.push('data: ' + obj + '\n\n');
  }
  parts.push('data: [DONE]\n\n');
  return Buffer.from(parts.join(''), 'utf8');
}

function runSse(buf, sizes) {
  const stats = new Stats();
  const p = new SseParser({ maxDepth: 64, stats });
  let pos = 0;
  let ci = 0;
  const n = buf.length;
  while (pos < n) {
    let size = sizes[ci % sizes.length];
    ci++;
    if (pos + size > n) size = n - pos;
    if (size === 1) p.writeByte(buf[pos]);
    else p.writeBytes(buf.subarray(pos, pos + size));
    pos += size;
  }
  p.end();
  return summarize(stats, p.done);
}

// Resume at three offsets: feed prefix, snapshot->restore, feed suffix.
function runSseResume(buf, splits) {
  const stats = new Stats();
  let p = new SseParser({ maxDepth: 64, stats });
  let start = 0;
  for (const at of splits) {
    p.writeBytes(buf.subarray(start, at));
    const snap = JSON.stringify(p.snapshot());
    p = SseParser.restore(JSON.parse(snap), stats);
    start = at;
  }
  p.writeBytes(buf.subarray(start));
  p.end();
  return summarize(stats, p.done);
}

function summarize(s, done) {
  return {
    frames: s.frames,
    events: s.events,
    strings: s.strings,
    numbers: s.numbers,
    objects: s.objects,
    arrays: s.arrays,
    max_depth_seen: s.maxDepthSeen,
    done,
    checksum: s.checksum(),
  };
}

function same(a, b) {
  return (
    a.frames === b.frames &&
    a.events === b.events &&
    a.strings === b.strings &&
    a.numbers === b.numbers &&
    a.objects === b.objects &&
    a.arrays === b.arrays &&
    a.max_depth_seen === b.max_depth_seen &&
    a.done === b.done &&
    a.checksum === b.checksum
  );
}

// 12 adversarial malformed byte streams, one per documented invalid class.
function malformedStreams() {
  const out = [];
  const push = (s) => out.push(Buffer.isBuffer(s) ? s : Buffer.from(s, 'utf8'));
  const sse = (json) => `data: ${json}\n\n`;

  // 1. Overlong encoding (C0 AF) inside a data payload.
  push(Buffer.concat([
    Buffer.from('data: {"x":"', 'latin1'),
    Buffer.from([0xc0, 0xaf]),
    Buffer.from('"}\n\n', 'latin1'),
  ]));
  // 2. Truncated multi-byte sequence at EOF.
  push(Buffer.concat([
    Buffer.from('data: {"x":"ab', 'latin1'),
    Buffer.from([0xe4, 0xb8]),
  ]));
  // 3. Lone high surrogate escape.
  push(sse('{"x":"\\uD800"}'));
  // 4. Lone low surrogate escape.
  push(sse('{"x":"\\uDC00"}'));
  // 5. Unescaped control character inside string.
  push(Buffer.from('data: {"x":"a\u0001b"}\n\n', 'latin1'));
  // 6. Illegal number literal (leading zero).
  push(sse('{"x":01}'));
  // 7. Duplicate object key at the same level.
  push(sse('{"a":1,"a":2}'));
  // 8. Nesting depth exceeding limit.
  push(sse('['.repeat(80) + ']'.repeat(80)));
  // 9. Illegal escape character.
  push(sse('{"x":"\\q"}'));
  // 10. Stray continuation byte (0x80) as invalid lead.
  push(Buffer.concat([
    Buffer.from('data: {"x":"', 'latin1'),
    Buffer.from([0x80]),
    Buffer.from('"}\n\n', 'latin1'),
  ]));
  // 11. Code point above U+10FFFF (F4 90 80 80).
  push(Buffer.concat([
    Buffer.from('data: {"x":"', 'latin1'),
    Buffer.from([0xf4, 0x90, 0x80, 0x80]),
    Buffer.from('"}\n\n', 'latin1'),
  ]));
  // 12. UTF-8 encoded surrogate code point (ED A0 80).
  push(Buffer.concat([
    Buffer.from('data: {"x":"', 'latin1'),
    Buffer.from([0xed, 0xa0, 0x80]),
    Buffer.from('"}\n\n', 'latin1'),
  ]));
  return out;
}

function rejects(buf) {
  try {
    const p = new SseParser({ maxDepth: 64, stats: new Stats() });
    p.writeBytes(buf);
    p.end();
    return false;
  } catch {
    return true;
  }
}

export function runBench() {
  const t0 = process.hrtime.bigint();
  const N = 1500;
  const stream = buildStream(N);

  const whole = runSse(stream, [stream.length || 1]);
  const bytewise = runSse(stream, [1]);
  const primes = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31];
  const primewise = runSse(stream, primes);
  // Three mid-stream resume points, deliberately at awkward byte offsets.
  const L = stream.length;
  const splits = [Math.floor(L / 4) + 1, Math.floor(L / 2) + 3, Math.floor((3 * L) / 4) + 7];
  const resumed = runSseResume(stream, splits);

  const invarianceOk =
    whole.frames === N &&
    same(whole, bytewise) &&
    same(whole, primewise) &&
    same(whole, resumed);

  const malformed = malformedStreams();
  let rejected = 0;
  for (const m of malformed) if (rejects(m)) rejected++;

  // Continuous re-execution must yield an identical checksum.
  const repeat = runSse(stream, [1]);
  const checksumStable = repeat.checksum === whole.checksum && same(repeat, whole);

  const seconds = Number(process.hrtime.bigint() - t0) / 1e9;
  const peakRss = process.resourceUsage().maxRSS * 1024;

  const ok =
    invarianceOk &&
    resumed.done === true &&
    rejected === 12 &&
    checksumStable &&
    seconds <= 0.45 &&
    peakRss <= 128 * 1024 * 1024;

  process.stdout.write(
    JSON.stringify({
      ok,
      frames: whole.frames,
      invariance_ok: invarianceOk,
      resume_ok: same(whole, resumed),
      rejected_malformed: rejected,
      checksum: whole.checksum,
      seconds,
      peak_rss_bytes: peakRss,
    }) + '\n'
  );
  return ok ? 0 : 1;
}
