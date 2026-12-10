import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

function withPackage(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'desktop-test-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

function cli(command, file) {
  return JSON.parse(execFileSync(process.execPath, ['deskshield.mjs', command, file], { encoding: 'utf8' }));
}

test('a bulletin window retains its declared safe channel and notice', (t) => {
  const directory = withPackage(t);
  const file = path.join(directory, 'desktop.json');
  fs.writeFileSync(file, JSON.stringify({ windows: { bulletin: {
    webPreferences: { preload: 'preload/bulletin.cjs' },
    exposedIpc: ['bulletin:open'],
    notice: '<p><strong>版本通告</strong></p>',
  } } }));
  const result = cli('clean', file);
  assert.equal(result.ok, true);
  assert.deepEqual(result.config.windows.bulletin.exposedIpc, ['bulletin:open']);
  assert.equal(result.config.windows.bulletin.webPreferences.contextIsolation, true);
  assert.equal(result.config.windows.bulletin.notice, '<p><strong>版本通告</strong></p>');
});

test('a registered renderer and its strong file digest are recognized', (t) => {
  const directory = withPackage(t);
  const body = 'export const bulletin = 1;\n';
  const seal = 'sha384-' + createHash('sha384').update(body).digest('base64');
  fs.mkdirSync(path.join(directory, 'render'));
  fs.writeFileSync(path.join(directory, 'render/bulletin.js'), body);
  fs.writeFileSync(path.join(directory, 'desktop-layout.json'), JSON.stringify({
    rendererModules: [{ key: 'bulletin', path: 'render/bulletin.js', eager: true, seal }],
  }));
  const result = cli('audit', directory);
  assert.equal(result.ok, true);
  assert.deepEqual(result.orphan_assets, []);
  assert.deepEqual(result.broken_refs, []);
  assert.deepEqual(result.sri_failures, []);
});
