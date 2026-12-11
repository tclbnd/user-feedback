import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'cspaudit.mjs');

test('rejects missing or unknown subcommand with INVALID', () => {
  const r = spawnSync(process.execPath, [BIN, 'unknown'], { cwd: ROOT, encoding: 'utf8', timeout: 15000 });
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });
});
