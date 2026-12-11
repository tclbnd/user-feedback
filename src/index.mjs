import fs from 'node:fs';

// Naive baseline prototype: concatenates all modules per entry without symbol shaking, chunk splitting, or VLQ sourcemaps.
export function bundleSpec(spec) {
  const modules = spec.modules || {};
  const entries = spec.entries || [];
  let totalSymbols = 0;
  for (const m of Object.values(modules)) {
    totalSymbols += Object.keys(m.symbols || {}).length;
  }
  const chunks = entries.map((e) => {
    const names = Object.keys(modules).sort();
    const lines = [];
    for (const nm of names) {
      const mod = modules[nm];
      if (mod.sideEffectCode) lines.push(mod.sideEffectCode.code);
      for (const s of Object.keys(mod.symbols || {}).sort()) lines.push(mod.symbols[s].code);
    }
    const code = lines.join('\n');
    return {
      name: e.name,
      kind: 'entry',
      modules: names,
      bytes: Buffer.byteLength(code, 'utf8'),
      code,
      sourcemap: { version: 3, sources: names, mappings: '' },
    };
  });
  return {
    ok: true,
    total_symbols: totalSymbols,
    kept_symbols: totalSymbols,
    removed_symbols: 0,
    shaken_ratio: 0,
    chunks,
    checksum: '0000000000000000',
  };
}

export function main(argv) {
  if (argv[0] === 'bundle' && argv[1]) {
    try {
      const spec = JSON.parse(fs.readFileSync(argv[1], 'utf8'));
      console.log(JSON.stringify(bundleSpec(spec)));
      return 0;
    } catch {
      console.log(JSON.stringify({ ok: false, error: 'INVALID' }));
      return 1;
    }
  }
  console.log(JSON.stringify({ ok: false, error: 'INVALID' }));
  return 1;
}
