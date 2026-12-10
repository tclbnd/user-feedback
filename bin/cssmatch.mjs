#!/usr/bin/env node
import { readFileSync } from 'node:fs';
import { InvalidInputError, runBench, runCase } from '../src/index.mjs';

function main(argv) {
  const [cmd, file] = argv;
  try {
    if (cmd === 'bench' && argv.length === 1) {
      const res = runBench();
      process.stdout.write(`${JSON.stringify(res)}\n`);
      return res.ok ? 0 : 1;
    }
    if (cmd === 'run' && argv.length === 2) {
      const raw = readFileSync(file, 'utf8');
      const spec = JSON.parse(raw);
      const res = runCase(spec);
      process.stdout.write(`${JSON.stringify(res)}\n`);
      return 0;
    }
    process.stdout.write('{"error":"INVALID"}\n');
    return 1;
  } catch (err) {
    if (err instanceof InvalidInputError || err instanceof SyntaxError || err?.code === 'ENOENT') {
      process.stdout.write('{"error":"INVALID"}\n');
      return 1;
    }
    process.stdout.write('{"error":"INVALID"}\n');
    return 1;
  }
}

process.exitCode = main(process.argv.slice(2));
