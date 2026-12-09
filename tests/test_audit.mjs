import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { auditKioskUi } from '../boardingguard.mjs';

const TMP_BASE = process.env.BOARDINGGUARD_TMP || join(process.cwd(), '.test-tmp');
mkdirSync(TMP_BASE, { recursive: true });

function makeDist(layout) {
  const root = mkdtempSync(join(TMP_BASE, 'kiosk-'));
  for (const [rel, content] of Object.entries(layout.files || {})) {
    const abs = join(root, rel);
    mkdirSync(join(abs, '..'), { recursive: true });
    writeFileSync(abs, content);
  }
  writeFileSync(join(root, 'kiosk-ui-manifest.json'), JSON.stringify(layout.manifest));
  return root;
}

const sri = (alg, buf) => `${alg}-${createHash(alg).update(buf).digest('base64')}`;

test('broken refs, traversal rejection and no duplicate sri alarms for missing files', () => {
  const entry = Buffer.from('export const a = 1;\n');
  const root = makeDist({
    manifest: {
      bundles: {
        app: { entry: 'nested/app.mjs', sri: sri('sha256', entry), deps: [], assets: ['nested/missing.png'] },
        bad: { entry: 'gone.mjs', sri: 'sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=', deps: [], assets: [] },
        evil: { entry: 'nested/app.mjs', sri: sri('sha256', entry), deps: ['../../escape.mjs'], assets: [] },
      },
    },
    files: { 'nested/app.mjs': entry },
  });
  const r = auditKioskUi(root);
  assert.equal(r.ok, true);
  assert.deepEqual(r.broken_refs, [
    { bundle: 'app', path: 'nested/missing.png' },
    { bundle: 'bad', path: 'gone.mjs' },
    { bundle: 'evil', path: '../../escape.mjs' },
  ]);
  assert.deepEqual(r.sri_issues, []);
  rmSync(root, { recursive: true, force: true });
});

test('sri reasons: missing, weak, mismatch, malformed', () => {
  const a = Buffer.from('a'), b = Buffer.from('b'), c = Buffer.from('c'), d = Buffer.from('d');
  const root = makeDist({
    manifest: {
      bundles: {
        miss: { entry: 'a.js', deps: [], assets: [] },
        weak: { entry: 'b.js', sri: 'sha1-whatever', deps: [], assets: [] },
        mm: { entry: 'c.js', sri: sri('sha256', Buffer.from('other')), deps: [], assets: [] },
        bad: { entry: 'd.js', sri: 'sha256-not-base64!!!', deps: [], assets: [] },
        good: { entry: 'e.js', sri: sri('sha384', Buffer.from('e')), deps: [], assets: [] },
      },
    },
    files: { 'a.js': a, 'b.js': b, 'c.js': c, 'd.js': d, 'e.js': Buffer.from('e') },
  });
  const r = auditKioskUi(root);
  const byBundle = Object.fromEntries(r.sri_issues.map(x => [x.bundle, x.reason]));
  assert.equal(byBundle.miss, 'missing');
  assert.equal(byBundle.weak, 'weak_algorithm');
  assert.equal(byBundle.mm, 'mismatch');
  assert.equal(byBundle.bad, 'malformed');
  assert.equal(r.sri_issues.length, 4);
  rmSync(root, { recursive: true, force: true });
});

test('orphan assets exclude maps and manifest, include deep unreferenced files', () => {
  const entry = Buffer.from('x');
  const root = makeDist({
    manifest: { bundles: { app: { entry: 'deep/run/app.mjs', sri: sri('sha256', entry), deps: [], assets: ['deep/run/used.css'] } } },
    files: {
      'deep/run/app.mjs': entry,
      'deep/run/used.css': '.a{}',
      'deep/run/app.mjs.map': '{}',
      'deep/run/orphan.js': '// orphan',
      'top.txt': 'hi',
    },
  });
  const r = auditKioskUi(root);
  assert.deepEqual(r.orphan_assets, ['deep/run/orphan.js', 'top.txt']);
  rmSync(root, { recursive: true, force: true });
});

test('module dependency cycles across bundles', () => {
  const root = makeDist({
    manifest: {
      bundles: {
        a: { entry: 'a.js', sri: sri('sha256', Buffer.from('a')), deps: ['b'], assets: [] },
        b: { entry: 'b.js', sri: sri('sha256', Buffer.from('b')), deps: ['c'], assets: [] },
        c: { entry: 'c.js', sri: sri('sha256', Buffer.from('c')), deps: ['a'], assets: [] },
        d: { entry: 'd.js', sri: sri('sha256', Buffer.from('d')), deps: ['b'], assets: [] },
      },
    },
    files: { 'a.js': 'a', 'b.js': 'b', 'c.js': 'c', 'd.js': 'd' },
  });
  const r = auditKioskUi(root);
  assert.deepEqual(r.module_cycles, [['a', 'b', 'c']]);
  rmSync(root, { recursive: true, force: true });
});

test('credential reverse location through external, inline and indexed maps', () => {
  // sourcesContent holds the original source; mappings pin the generated token
  const token = 'DCS_KEY_ABCDEF0123456789';
  const sourceLine = `const key = '${token}';`;
  const source = 'src/secret.js';

  const encVlq = (value) => {
    let n = value < 0 ? ((-value) << 1) | 1 : value << 1;
    let out = '';
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    while (true) {
      let digit = n & 31;
      n >>= 5;
      if (n > 0) digit |= 32;
      out += chars[digit];
      if (n === 0) break;
    }
    return out;
  };

  const pad = ' '.repeat(20);
  const scriptLine = `${pad}${sourceLine}`;
  const genCol = scriptLine.indexOf(token);   // 0-based generated column
  const srcCol = sourceLine.indexOf(token);    // 0-based source column
  // the token sits on generated line index 1 (after "function go(){"); source line index 0
  const mapObj = {
    version: 3,
    sources: [source],
    sourcesContent: [sourceLine],
    mappings: ';' + encVlq(genCol) + encVlq(0) + encVlq(0) + encVlq(srcCol),
  };

  const script = `function go(){\n${scriptLine}\n}\n//# sourceMappingURL=secret.js.map\n`;

  // external map
  const root1 = makeDist({
    manifest: { bundles: { app: { entry: 'app.mjs', sri: sri('sha256', Buffer.from(script)), deps: [], assets: [] } } },
    files: { 'app.mjs': script, 'secret.js.map': JSON.stringify(mapObj) },
  });
  const r1 = auditKioskUi(root1);
  assert.equal(r1.credential_locations.length, 1);
  const loc1 = r1.credential_locations[0];
  assert.equal(loc1.file, 'app.mjs');
  assert.equal(loc1.line, 2);
  assert.equal(loc1.column, genCol + 1);
  assert.equal(loc1.source, source);
  assert.equal(loc1.source_line, 1);
  assert.equal(loc1.source_column, srcCol + 1);
  assert.equal(loc1.confirmed, true);
  rmSync(root1, { recursive: true, force: true });

  // inline base64 map with charset parameter
  const inline = script.replace(
    'secret.js.map',
    `data:application/json;charset=utf-8;base64,${Buffer.from(JSON.stringify(mapObj)).toString('base64')}`);
  const root2 = makeDist({
    manifest: { bundles: { app: { entry: 'app.mjs', sri: sri('sha256', Buffer.from(inline)), deps: [], assets: [] } } },
    files: { 'app.mjs': inline },
  });
  const r2 = auditKioskUi(root2);
  assert.equal(r2.credential_locations.length, 1);
  assert.equal(r2.credential_locations[0].confirmed, true);
  rmSync(root2, { recursive: true, force: true });

  // indexed/sections map
  const indexed = {
    version: 3,
    sections: [{ offset: { line: 0, column: 0 }, map: mapObj }],
  };
  const root3 = makeDist({
    manifest: { bundles: { app: { entry: 'app.mjs', sri: sri('sha256', Buffer.from(script)), deps: [], assets: [] } } },
    files: { 'app.mjs': script, 'secret.js.map': JSON.stringify(indexed) },
  });
  const r3 = auditKioskUi(root3);
  assert.equal(r3.credential_locations.length, 1);
  assert.equal(r3.credential_locations[0].source_line, 1);
  assert.equal(r3.credential_locations[0].confirmed, true);
  rmSync(root3, { recursive: true, force: true });
});

test('corrupted mapping line is isolated and other lines still locate', () => {
  const token = 'DCS_KEY_ZZZZZZZZZZZZZZZZ';
  const srcLine3 = `const key = '${token}';`;
  const srcCol = srcLine3.indexOf(token);
  const encVlq = (value) => {
    let n = value < 0 ? ((-value) << 1) | 1 : value << 1;
    let out = '';
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    while (true) {
      let digit = n & 31;
      n >>= 5;
      if (n > 0) digit |= 32;
      out += chars[digit];
      if (n === 0) break;
    }
    return out;
  };
  // line 0 fine; line 1 corrupted; line 2 maps gen col 6 -> source line 3 (delta +2)
  const goodSeg = encVlq(6) + encVlq(0) + encVlq(2) + encVlq(srcCol);
  const mapObj = {
    version: 3,
    sources: ['src/s.js'],
    sourcesContent: ['line0\nline1\n' + srcLine3],
    mappings: `AAAA;!!!corrupt!!!;${goodSeg}`,
  };
  const scriptLine3 = ' '.repeat(6) + srcLine3;
  const genCol = scriptLine3.indexOf(token);
  const script = `a;\nbroken;\n${scriptLine3}\n//# sourceMappingURL=s.js.map\n`;
  const root = makeDist({
    manifest: { bundles: { app: { entry: 'app.mjs', sri: sri('sha256', Buffer.from(script)), deps: [], assets: [] } } },
    files: { 'app.mjs': script, 's.js.map': JSON.stringify(mapObj) },
  });
  const r = auditKioskUi(root);
  assert.equal(r.credential_locations.length, 1);
  const loc = r.credential_locations[0];
  assert.equal(loc.line, 3);
  assert.equal(loc.column, genCol + 1);
  assert.equal(loc.source_line, 3);
  assert.equal(loc.source_column, srcCol + 1);
  assert.equal(loc.confirmed, true);
  rmSync(root, { recursive: true, force: true });
});
