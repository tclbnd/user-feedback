import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';
import { audit } from './release.mjs';
import { clean } from './policy.mjs';

try {
  const [command, input, ...extra] = process.argv.slice(2);
  let result;
  if (command === 'clean' && input && !extra.length) {
    result = clean(JSON.parse(readFileSync(input === '-' ? 0 : input, 'utf8')));
  } else if (command === 'audit' && input && !extra.length) {
    result = audit(input);
  } else if (command === 'bench' && !input) {
    const { replay } = await import('./bench.mjs');
    const started = performance.now();
    result = replay(clean, audit);
    result.seconds = (performance.now() - started) / 1000;
    result.rssMiB = process.resourceUsage().maxRSS / 1024;
  } else {
    throw new Error('usage: node storageshield.mjs clean <file|-> | audit <directory> | bench');
  }
  console.log(JSON.stringify(result));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
