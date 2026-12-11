import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const ROOT = path.resolve(import.meta.dirname, '..');
const BIN = path.join(ROOT, 'bin', 'bundlegraph.mjs');

test('basic bundle output smoke', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/a.js', usedExports: ['run'] }],
    modules: {
      'src/a.js': {
        sideEffects: false,
        symbols: { run: { code: 'function run(){return 1;}', line: 1, col: 0, deps: [], imports: [] } },
        exports: { run: 'run' },
      },
    },
  };
  const td = fs.mkdtempSync(path.join(os.tmpdir(), 'bg-'));
  try {
    const p = path.join(td, 'spec.json');
    fs.writeFileSync(p, JSON.stringify(spec));
    const out = execFileSync(process.execPath, [BIN, 'bundle', p], { cwd: ROOT, encoding: 'utf8' });
    const obj = JSON.parse(out.trim());
    assert.equal(obj.ok, true);
    assert.equal(obj.chunks.length, 1);
  } finally {
    fs.rmSync(td, { recursive: true, force: true });
  }
});
