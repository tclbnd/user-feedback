import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

function cli(...args) {
  return JSON.parse(execFileSync(process.execPath, ['storageshield.mjs', ...args], { encoding: 'utf8' }));
}

test('valid intake form and plain HTTP refusal', () => {
  const [good, bad] = cli('clean', 'examples/intake.json');
  assert.equal(good.policy.filenameNote, '<strong>Receipt photo</strong>');
  assert.equal(good.policy.description, '<p style="color:blue">Keep the original document.</p>');
  assert.deepEqual(bad, { id: 'unapproved', accepted: false, reasons: ['upload-url'] });
});

test('complete delivery inventory', () => {
  const root = mkdtempSync(join(tmpdir(), 'storageshield-basic-'));
  try {
    mkdirSync(join(root, 'dist'));
    const content = 'export const hello = true;\n';
    const digest = 'sha256-' + createHash('sha256').update(content).digest('base64');
    for (const file of ['index.mjs', 'worker.mjs']) writeFileSync(join(root, 'dist', file), content);
    writeFileSync(join(root, 'release.json'), JSON.stringify({ modules: {
      main: { entry: 'index.mjs', worker: 'worker.mjs', integrity: { 'index.mjs': digest, 'worker.mjs': digest } },
    } }));
    assert.deepEqual(cli('audit', root), { issues: [], cycles: [], credentials: [] });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
