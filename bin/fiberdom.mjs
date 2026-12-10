#!/usr/bin/env node
import { readFileSync } from 'node:fs';
import { InvalidInputError, runBench, runScenario } from '../src/index.mjs';

const args = process.argv.slice(2);
if (args.length === 1 && args[0] === 'bench') {
  const rep = runBench();
  process.stdout.write(`${JSON.stringify(rep)}\n`);
  process.exit(rep.ok ? 0 : 1);
}
if (args.length === 2 && args[0] === 'run') {
  try {
    const raw = readFileSync(args[1], 'utf8');
    const parsed = JSON.parse(raw);
    const out = runScenario(parsed);
    process.stdout.write(`${JSON.stringify(out)}\n`);
    process.exit(0);
  } catch (err) {
    if (err instanceof InvalidInputError || err instanceof SyntaxError || err?.code === 'ENOENT') {
      process.stdout.write('{"error":"INVALID"}\n');
      process.exit(1);
    }
    throw err;
  }
}
process.stderr.write('usage: node bin/fiberdom.mjs run <case.json> | bench\n');
process.exit(2);
