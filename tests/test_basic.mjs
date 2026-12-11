import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'cssspec.mjs');

function run(args) {
  return spawnSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8', timeout: 20000 });
}

test('basic tag/class/id cascade and simple custom property', () => {
  const td = fs.mkdtempSync(path.join(os.tmpdir(), 'cssspec-basic-'));
  try {
    const p = path.join(td, 'doc.json');
    fs.writeFileSync(p, JSON.stringify({
      rules: [
        { layer: null, selector: 'div', decls: [{ prop: '--brand', value: 'navy', important: false }, { prop: 'color', value: 'gray', important: false }] },
        { layer: null, selector: '.card p', decls: [{ prop: 'color', value: 'var(--brand)', important: false }] },
        { layer: null, selector: '#hero', decls: [{ prop: 'background', value: 'white', important: false }] },
      ],
      tree: {
        tag: 'div', id: 'hero', classes: ['card'],
        children: [{ tag: 'p', id: 'lead' }],
      },
    }), 'utf8');
    const r = run(['compute', p]);
    assert.equal(r.status, 0, r.stdout + r.stderr);
    const j = JSON.parse(r.stdout.trim());
    assert.equal(j.ok, true);
    assert.equal(j.computed.hero.background, 'white');
    assert.equal(j.computed.lead.color, 'navy');

    const bad = run(['unknown']);
    assert.equal(bad.status, 1);
    assert.deepEqual(JSON.parse(bad.stdout.trim()), { ok: false, error: 'INVALID' });
  } finally {
    fs.rmSync(td, { recursive: true, force: true });
  }
});
