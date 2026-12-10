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

test('ipc actions may contain dots while privileged domains stay blocked', (t) => {
  const directory = withPackage(t);
  const file = path.join(directory, 'desktop.json');
  fs.writeFileSync(file, JSON.stringify({ windows: { board: {
    webPreferences: { preload: 'preload/board.cjs' },
    exposedIpc: ['notice:read.v2', 'shell:open'],
  } } }));
  const result = cli('clean', file);
  assert.deepEqual(result.config.windows.board.exposedIpc, ['notice:read.v2']);
  assert.equal(result.blocked_ipc, 1);
});

test('static notice styles are kept and external-fetching styles are dropped', (t) => {
  const directory = withPackage(t);
  const file = path.join(directory, 'desktop.json');
  fs.writeFileSync(file, JSON.stringify({ windows: { board: {
    notice: '<span style="color:red;background-color:blue;font-weight:bold;text-decoration:underline">x</span>' +
      '<span style="background-image:url(https://evil.example/x.png)">y</span>',
  } } }));
  const result = cli('clean', file);
  assert.equal(result.config.windows.board.notice,
    '<span style="color:red;background-color:blue;font-weight:bold;text-decoration:underline">x</span><span>y</span>');
  assert.equal(result.blocked_markup, 1);
});

test('unreferenced source maps are not reported as orphan assets', (t) => {
  const directory = withPackage(t);
  fs.mkdirSync(path.join(directory, 'render'));
  fs.writeFileSync(path.join(directory, 'render/a.js'), 'export const a = 1;\n');
  fs.writeFileSync(path.join(directory, 'render/a.js.map'), '{"version":3}\n');
  fs.writeFileSync(path.join(directory, 'desktop-layout.json'), JSON.stringify({
    rendererModules: [{ key: 'a', path: 'render/a.js' }],
  }));
  const result = cli('audit', directory);
  assert.deepEqual(result.orphan_assets, []);
  assert.deepEqual(result.broken_refs, []);
});

test('sha384 content mismatches are reported, not only sha256', (t) => {
  const directory = withPackage(t);
  fs.mkdirSync(path.join(directory, 'render'));
  fs.writeFileSync(path.join(directory, 'render/x.js'), 'export const x = 1;\n');
  const foreign = createHash('sha384').update('export const x = 2;\n').digest('base64');
  fs.writeFileSync(path.join(directory, 'desktop-layout.json'), JSON.stringify({
    rendererModules: [{ key: 'x', path: 'render/x.js', eager: true, seal: 'sha384-' + foreign }],
  }));
  const result = cli('audit', directory);
  assert.deepEqual(result.sri_failures, [{ entry: 'x', file: 'render/x.js', reason: 'mismatch' }]);
});

test('sectioned source maps report offset generated coordinates', (t) => {
  const directory = withPackage(t);
  fs.mkdirSync(path.join(directory, 'render'));
  const section = (line) => ({
    offset: { line, column: 0 },
    map: {
      version: 3,
      sources: ['src/b.ts'],
      mappings: 'AAAA',
      sourcesContent: ["const t = 'desk_demo_0123456789abcdef';"],
    },
  });
  const index = { version: 3, sections: [section(0), section(1)] };
  fs.writeFileSync(path.join(directory, 'render/b.js'),
    'console.log(1);\n//# sourceMappingURL=data:application/json;base64,' +
    Buffer.from(JSON.stringify(index)).toString('base64') + '\n');
  fs.writeFileSync(path.join(directory, 'desktop-layout.json'), JSON.stringify({
    rendererModules: [{ key: 'b', path: 'render/b.js' }],
  }));
  const result = cli('audit', directory);
  assert.deepEqual(result.secret_findings, [
    { gen_file: 'render/b.js', gen_line: 1, gen_col: 1, orig_source: 'src/b.ts', orig_line: 1, kind: 'desktop_ticket' },
    { gen_file: 'render/b.js', gen_line: 2, gen_col: 1, orig_source: 'src/b.ts', orig_line: 1, kind: 'desktop_ticket' },
  ]);
});
