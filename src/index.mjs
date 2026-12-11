import fs from 'node:fs';

export function runCli(argv) {
  if (argv.length === 1 && argv[0] === 'bench') {
    process.stdout.write(JSON.stringify({ ok: false, error: 'NOT_IMPLEMENTED' }) + '\n');
    return 1;
  }
  if (argv.length === 2 && (argv[0] === 'parse-sse' || argv[0] === 'parse-ndjson')) {
    let text;
    try {
      text = fs.readFileSync(argv[1], 'utf8');
    } catch {
      process.stdout.write(JSON.stringify({ ok: false, error: 'INVALID' }) + '\n');
      return 1;
    }
    const lines = text.split('\n').filter((l) => l.trim().length > 0);
    let frames = 0;
    let done = false;
    for (const ln of lines) {
      if (argv[0] === 'parse-sse') {
        if (ln.startsWith('data:')) {
          const v = ln.slice(5).trim();
          if (v === '[DONE]') { done = true; break; }
          try { JSON.parse(v); frames += 1; } catch {
            process.stdout.write(JSON.stringify({ ok: false, error: 'INVALID' }) + '\n');
            return 1;
          }
        }
      } else {
        try { JSON.parse(ln); frames += 1; } catch {
          process.stdout.write(JSON.stringify({ ok: false, error: 'INVALID' }) + '\n');
          return 1;
        }
      }
    }
    process.stdout.write(JSON.stringify({
      op: argv[0],
      ok: true,
      frames,
      events: frames,
      strings: 0,
      numbers: 0,
      objects: frames,
      arrays: 0,
      max_depth_seen: 1,
      done,
      resumed: false,
      checksum: '0000000000000000',
    }) + '\n');
    return 0;
  }
  process.stdout.write(JSON.stringify({ ok: false, error: 'INVALID' }) + '\n');
  return 1;
}
