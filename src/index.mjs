import fs from 'node:fs';
import { bundleSpec } from './lib/bundle.mjs';
import { InvalidSpecError } from './lib/validate.mjs';
import { runBenchmark } from './lib/bench.mjs';

export { bundleSpec } from './lib/bundle.mjs';
export { validateSpec, InvalidSpecError } from './lib/validate.mjs';
export { runBenchmark, buildBenchSpec } from './lib/bench.mjs';
export { decodeMappings, encodeVLQ, decodeVLQ } from './lib/vlq.mjs';

function invalid() {
  console.log(JSON.stringify({ ok: false, error: 'INVALID' }));
  return 1;
}

export function main(argv) {
  if (!Array.isArray(argv) || argv.length === 0) return invalid();
  const command = argv[0];

  if (command === 'bundle') {
    if (argv.length !== 2) return invalid();
    let spec;
    try {
      spec = JSON.parse(fs.readFileSync(argv[1], 'utf8'));
    } catch {
      return invalid();
    }
    try {
      const result = bundleSpec(spec);
      console.log(JSON.stringify(result));
      return 0;
    } catch (err) {
      if (err instanceof InvalidSpecError) return invalid();
      return invalid();
    }
  }

  if (command === 'bench') {
    if (argv.length !== 1) return invalid();
    try {
      const report = runBenchmark();
      console.log(JSON.stringify(report));
      return report.ok ? 0 : 1;
    } catch {
      return invalid();
    }
  }

  return invalid();
}

