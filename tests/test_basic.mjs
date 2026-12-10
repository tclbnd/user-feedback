import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const ENTRY = join(ROOT, 'src', 'rxgraph.mjs');

function runOps(lines) {
  const td = mkdtempSync(join(tmpdir(), 'rx_basic_'));
  try {
    const p = join(td, 'ops.txt');
    writeFileSync(p, lines.join('\n') + '\n', 'utf8');
    const out = execFileSync(process.execPath, [ENTRY, 'run', p], { encoding: 'utf8', timeout: 15000 });
    return out.trim().split('\n').filter(Boolean).map(l => JSON.parse(l));
  } finally {
    rmSync(td, { recursive: true, force: true });
  }
}

const out = runOps([
  'SIGNAL a 2',
  'COMPUTED b mul(get(a), 3)',
  'EFFECT e b',
  'GET b',
  'SET a 5',
  'GET b',
  'STATS',
]);
assert.equal(out[0].ok, true);
assert.equal(out[0].value, 6);
assert.equal(out[1].ok, true);
assert.equal(out[1].value, 15);
const st = out[out.length - 1];
assert.deepEqual(st.effects.e.log, [6, 15]);
console.log('test_basic OK');
