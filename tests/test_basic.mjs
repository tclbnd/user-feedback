import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'streamjson.mjs');

function run(args) {
  return spawnSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8' });
}

test('basic single-line sse and invalid cli handling', () => {
  const td = fs.mkdtempSync(path.join(ROOT, '.tmp-basic-'));
  try {
    const sseFile = path.join(td, 'sample.sse');
    fs.writeFileSync(sseFile, 'data: {"id":"tc1","text":"ok"}\n\ndata: [DONE]\n\n', 'utf8');
    const r = run(['parse-sse', sseFile]);
    assert.equal(r.status, 0, r.stdout + r.stderr);
    const j = JSON.parse(r.stdout.trim());
    assert.equal(j.ok, true);
    assert.equal(j.frames, 1);
    assert.equal(j.done, true);

    const bad = run(['unknown']);
    assert.equal(bad.status, 1);
    assert.deepEqual(JSON.parse(bad.stdout.trim()), { ok: false, error: 'INVALID' });
  } finally {
    try { fs.rmSync(td, { recursive: true, force: true }); } catch { /* best-effort cleanup */ }
  }
});
