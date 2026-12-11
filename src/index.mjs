import fs from 'node:fs';
import { JsonParser, JsonError } from './json.mjs';
import { SseParser } from './sse.mjs';
import { Stats } from './stats.mjs';
import { runBench } from './bench.mjs';

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}
function invalid() {
  emit({ ok: false, error: 'INVALID' });
  return 1;
}

function parseUint(s) {
  if (!/^[0-9]+$/.test(s)) return null;
  const n = Number(s);
  if (!Number.isSafeInteger(n)) return null;
  return n;
}

// Parse `--chunk-sizes 1,3,7` -> [1,3,7]; each must be positive integer.
function parseChunkSizes(s) {
  if (!/^[0-9]+(,[0-9]+)*$/.test(s)) return null;
  const out = s.split(',').map((x) => Number(x));
  for (const v of out) {
    if (!Number.isSafeInteger(v) || v <= 0) return null;
  }
  return out;
}

// Feed a byte buffer to the parser honouring the chunk-size cycle; if
// stopAt >= 0, stop after exactly `stopAt` total bytes (splitting a chunk).
function feedChunked(parser, buf, sizes, startOffset, stopAt) {
  let pos = 0;
  let consumed = startOffset;
  let ci = 0;
  const n = buf.length;
  while (pos < n) {
    let size = sizes[ci % sizes.length];
    ci++;
    if (pos + size > n) size = n - pos;
    if (stopAt >= 0 && consumed + size > stopAt) size = stopAt - consumed;
    if (size <= 0) break;
    if (size === 1) parser.writeByte(buf[pos]);
    else parser.writeBytes(buf.subarray(pos, pos + size));
    pos += size;
    consumed += size;
    if (stopAt >= 0 && consumed >= stopAt) break;
  }
  return consumed;
}

function runParse(op, file, sizes, maxDepth, resumeAt) {
  let buf;
  try {
    buf = fs.readFileSync(file);
  } catch {
    return invalid();
  }
  if (typeof buf === 'string') buf = Buffer.from(buf);
  if (resumeAt > buf.length) return invalid();

  const stats = new Stats();
  const mk = () =>
    op === 'parse-sse'
      ? new SseParser({ maxDepth, stats })
      : new JsonParser({ maxDepth, multi: true, stats });

  let parser = mk();
  try {
    if (resumeAt >= 0) {
      // Consume exactly resumeAt bytes, then snapshot + rebuild.
      feedChunked(parser, buf, sizes, 0, resumeAt);
      let snap;
      try {
        snap = JSON.stringify(parser.snapshot());
      } catch {
        return invalid();
      }
      parser =
        op === 'parse-sse'
          ? SseParser.restore(JSON.parse(snap), stats)
          : JsonParser.restore(JSON.parse(snap), stats);
      feedChunked(parser, buf.subarray(resumeAt), sizes, resumeAt, -1);
    } else {
      feedChunked(parser, buf, sizes, 0, -1);
    }
    parser.end();
  } catch (e) {
    return invalid();
  }

  const s = stats;
  emit({
    op,
    ok: true,
    frames: s.frames,
    events: s.events,
    strings: s.strings,
    numbers: s.numbers,
    objects: s.objects,
    arrays: s.arrays,
    max_depth_seen: s.maxDepthSeen,
    done: op === 'parse-sse' ? parser.done : false,
    resumed: resumeAt >= 0,
    checksum: s.checksum(),
  });
  return 0;
}

export function runCli(argv) {
  if (argv.length === 1 && argv[0] === 'bench') {
    return runBench();
  }
  if (argv.length < 2) return invalid();
  const op = argv[0];
  if (op !== 'parse-sse' && op !== 'parse-ndjson') return invalid();
  const file = argv[1];
  if (file.startsWith('--')) return invalid();

  let sizes = [1 << 30];
  let maxDepth = 64;
  let resumeAt = -1;
  let i = 2;
  const seen = new Set();
  while (i < argv.length) {
    const a = argv[i];
    if (a === '--chunk-sizes' || a === '--max-depth' || a === '--resume-at') {
      if (seen.has(a)) return invalid();
      seen.add(a);
      if (i + 1 >= argv.length) return invalid();
      const v = argv[i + 1];
      if (a === '--chunk-sizes') {
        const cs = parseChunkSizes(v);
        if (!cs) return invalid();
        sizes = cs;
      } else if (a === '--max-depth') {
        const d = parseUint(v);
        if (d === null || d < 1 || d > 512) return invalid();
        maxDepth = d;
      } else {
        const r = parseUint(v);
        if (r === null) return invalid();
        resumeAt = r;
      }
      i += 2;
    } else {
      return invalid();
    }
  }

  return runParse(op, file, sizes, maxDepth, resumeAt);
}
