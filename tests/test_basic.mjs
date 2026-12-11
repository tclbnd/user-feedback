import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'trafficmesh.mjs');

function run(args) {
  return spawnSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8', timeout: 20000 });
}

test('basic single-version simulate and invalid cli', () => {
  const td = fs.mkdtempSync(path.join(os.tmpdir(), 'trafficmesh-basic-'));
  try {
    const p = path.join(td, 'basic.json');
    fs.writeFileSync(p, JSON.stringify({
      upstreams: [{ id: 'v1-a', version: 'v1', delayMs: 1, failRate: 0.0 }],
      weights: { v1: 1.0 },
      requests: 10,
      concurrency: 2,
    }), 'utf8');
    const r = run(['simulate', p]);
    assert.equal(r.status, 0, r.stdout + r.stderr);
    const j = JSON.parse(r.stdout.trim());
    assert.equal(j.ok, true);
    assert.equal(j.total_requests, 10);
    assert.equal(j.succeeded, 10);

    const bad = run(['unknown']);
    assert.equal(bad.status, 1);
    assert.deepEqual(JSON.parse(bad.stdout.trim()), { ok: false, error: 'INVALID' });
  } finally {
    fs.rmSync(td, { recursive: true, force: true });
  }
});
