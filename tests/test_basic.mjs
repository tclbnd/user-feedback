import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { bundleSpec } from '../src/index.mjs';
import { decodeMappings } from '../src/lib/vlq.mjs';

const ROOT = path.resolve(import.meta.dirname, '..');
const BIN = path.join(ROOT, 'bin', 'bundlegraph.mjs');

function runCli(args, input) {
  const td = fs.mkdtempSync(path.join(os.tmpdir(), 'bg-'));
  try {
    const p = path.join(td, 'spec.json');
    if (input !== undefined) fs.writeFileSync(p, JSON.stringify(input));
    let stdout = '';
    let code = 0;
    try {
      stdout = execFileSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8' });
    } catch (err) {
      stdout = err.stdout ? err.stdout.toString() : '';
      code = err.status || 1;
    }
    return { code, stdout: stdout.trim(), specPath: p };
  } finally {
    fs.rmSync(td, { recursive: true, force: true });
  }
}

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

test('symbol-level tree shaking removes unreachable exports and whole modules', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['used'] }],
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: {
          used: { code: 'function used(){return 1;}', line: 1, col: 0, deps: [], imports: [] },
          localDead: { code: 'function localDead(){}', line: 2, col: 0, deps: [], imports: [] },
        },
        exports: { used: 'used' },
      },
      'src/dead.js': {
        sideEffects: false,
        symbols: { ghost: { code: 'const ghost=1;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { ghost: 'ghost' },
      },
    },
  };
  const r = bundleSpec(spec);
  assert.equal(r.total_symbols, 3);
  assert.equal(r.kept_symbols, 1);
  assert.equal(r.removed_symbols, 2);
  assert.ok(r.shaken_ratio > 0.66 && r.shaken_ratio < 0.67);
  const entry = r.chunks.find((c) => c.name === 'app');
  assert.deepEqual(entry.modules, ['src/main.js']);
  assert.equal(entry.code, 'function used(){return 1;}');
});

test('named imports with renaming and chained re-exports are traced precisely', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['renamed'] }],
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: {
          x: {
            code: 'const x=orig();',
            line: 3,
            col: 2,
            deps: [],
            imports: [{ from: 'src/mid.js', imported: 'renamed' }],
          },
        },
        exports: { renamed: 'x' },
      },
      'src/mid.js': {
        sideEffects: false,
        exports: { renamed: { from: 'src/leaf.js', imported: 'orig' } },
      },
      'src/leaf.js': {
        sideEffects: false,
        symbols: { orig: { code: 'function orig(){return 7;}', line: 8, col: 4, deps: [], imports: [] } },
        exports: { orig: 'orig', other: 'orig' },
      },
    },
  };
  const r = bundleSpec(spec);
  assert.equal(r.kept_symbols, 2);
  const entry = r.chunks.find((c) => c.kind === 'entry');
  // The barrel module has no emitted statements of its own.
  assert.deepEqual(entry.modules.sort(), ['src/leaf.js', 'src/main.js']);
  assert.ok(entry.code.includes('function orig(){return 7;}'));
  assert.ok(entry.code.includes('const x=orig();'));
});

test('exportAll wildcard chains and local shadowing', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['*'] }],
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: {
          hub: {
            code: 'const hub=all();',
            line: 1,
            col: 0,
            deps: [],
            imports: [{ from: 'src/hub.js', imported: '*' }],
          },
        },
        exports: { hub: 'hub' },
      },
      'src/hub.js': {
        sideEffects: false,
        exportAll: ['src/a.js', 'src/b.js'],
        exports: { onlyHere: { from: 'src/a.js', imported: 'a1' } },
      },
      'src/a.js': {
        sideEffects: false,
        symbols: { a1: { code: 'const a1=1;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { a1: 'a1' },
      },
      'src/b.js': {
        sideEffects: false,
        symbols: { b1: { code: 'const b1=2;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { b1: 'b1' },
      },
    },
  };
  const r = bundleSpec(spec);
  const names = r.chunks.flatMap((c) => c.modules);
  for (const m of ['src/a.js', 'src/b.js', 'src/main.js']) assert.ok(names.includes(m), m);
  assert.ok(!names.includes('src/hub.js'), 'pure barrel emits no lines');
  assert.equal(r.removed_symbols, 0);
});

test('side-effect-only modules are retained without any symbol reference', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['run'] }],
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: {
          run: { code: 'function run(){}', line: 1, col: 0, deps: [], imports: [] },
        },
        exports: { run: 'run' },
        sideEffectImports: ['src/polyfill.js'],
      },
      'src/polyfill.js': {
        sideEffects: true,
        sideEffectCode: { code: 'globalThis.polyfilled=true;', line: 11, col: 0 },
        symbols: { neverUsed: { code: 'const neverUsed=0;', line: 2, col: 0, deps: [], imports: [] } },
      },
    },
  };
  const r = bundleSpec(spec);
  const entry = r.chunks.find((c) => c.kind === 'entry');
  assert.deepEqual(entry.modules, ['src/polyfill.js', 'src/main.js']);
  assert.equal(entry.code.split('\n')[0], 'globalThis.polyfilled=true;');
  assert.ok(!entry.code.includes('neverUsed'));
});

test('sideEffectCode deps and imports are activated with the side effect', () => {
  const spec = {
    entries: [{ name: 'app', module: 'm.js', usedExports: ['x'] }],
    modules: {
      'm.js': {
        sideEffects: true,
        sideEffectCode: {
          code: 'init();',
          line: 1,
          col: 0,
          deps: ['helper'],
          imports: [{ from: 'ext.js', imported: 'e' }],
        },
        symbols: {
          x: { code: 'var x=1;', line: 2, col: 0, deps: [], imports: [] },
          helper: { code: 'function helper(){}', line: 3, col: 0, deps: [], imports: [] },
        },
        exports: { x: 'x' },
      },
      'ext.js': {
        sideEffects: false,
        symbols: { e: { code: 'var e=2;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { e: 'e' },
      },
    },
  };
  const r = bundleSpec(spec);
  assert.equal(r.kept_symbols, 3);
  const chunk = r.chunks[0];
  assert.ok(chunk.code.includes('init();'));
  assert.ok(chunk.code.includes('function helper(){}'));
  assert.ok(chunk.code.includes('var e=2;'));
});

test('transitive local deps form a kept closure while orphans are shaken', () => {
  const spec = {
    entries: [{ name: 'app', module: 'm.js', usedExports: ['pub'] }],
    modules: {
      'm.js': {
        sideEffects: false,
        symbols: {
          pub: { code: 'function pub(){return priv();}', line: 1, col: 0, deps: ['priv'], imports: [] },
          priv: { code: 'function priv(){return deep();}', line: 2, col: 0, deps: ['deep'], imports: [] },
          deep: { code: 'function deep(){return 1;}', line: 3, col: 0, deps: [], imports: [] },
          orphan: { code: 'var orphan=0;', line: 4, col: 0, deps: [], imports: [] },
        },
        exports: { pub: 'pub' },
      },
    },
  };
  const r = bundleSpec(spec);
  assert.equal(r.total_symbols, 4);
  assert.equal(r.kept_symbols, 3);
  assert.equal(r.removed_symbols, 1);
});

test('explicit exports shadow wildcard re-exports', () => {
  const spec = {
    entries: [{ name: 'app', module: 'hub.js', usedExports: ['k'] }],
    modules: {
      'hub.js': {
        sideEffects: false,
        exportAll: ['wild.js'],
        exports: { k: { from: 'explicit.js', imported: 'real' } },
      },
      'wild.js': {
        sideEffects: false,
        symbols: { k: { code: 'const wildcard=0;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { k: 'k' },
      },
      'explicit.js': {
        sideEffects: false,
        symbols: { real: { code: 'const explicit=1;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { real: 'real' },
      },
    },
  };
  const r = bundleSpec(spec);
  const mods = r.chunks.flatMap((c) => c.modules);
  assert.ok(mods.includes('explicit.js'));
  assert.ok(!mods.includes('wild.js'), 'shadowed wildcard target is not pulled');
});

test('sideEffects true without sideEffectCode is retained but emits no lines', () => {
  const spec = {
    entries: [{ name: 'app', module: 'm.js', usedExports: ['x'] }],
    modules: {
      'm.js': {
        sideEffects: false,
        symbols: {
          x: {
            code: 'var x=1;',
            line: 1,
            col: 0,
            deps: [],
            imports: [{ from: 'se.js', imported: '*' }],
          },
        },
        exports: { x: 'x' },
      },
      'se.js': { sideEffects: true, exports: {} },
    },
  };
  const r = bundleSpec(spec);
  const chunk = r.chunks.find((c) => c.kind === 'entry');
  assert.ok(!chunk.modules.includes('se.js'));
  assert.ok(chunk.sourcemap.sources.every((s) => s !== 'se.js'));
  assert.equal(chunk.code, 'var x=1;');
});

test('pure modules with zero live symbols are fully eliminated', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['run'] }],
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: { run: { code: 'function run(){}', line: 1, col: 0, deps: [], imports: [] } },
        exports: { run: 'run' },
      },
      'src/sideonly.js': {
        sideEffects: true,
        sideEffectCode: { code: 'noexport();', line: 1, col: 0 },
      },
      'src/unreferenced-pure.js': {
        sideEffects: false,
        symbols: { x: { code: 'const x=1;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { x: 'x' },
      },
    },
  };
  const r = bundleSpec(spec);
  const mods = r.chunks.flatMap((c) => c.modules);
  assert.ok(!mods.includes('src/unreferenced-pure.js'));
  assert.ok(!mods.includes('src/sideonly.js'));
});

test('shared chunk extracts modules meeting both thresholds and entry chunks exclude them', () => {
  const libSym = (i) => ({
    code: 'function lib' + i + '(){return "' + 'q'.repeat(120) + '";}',
    line: 1 + i,
    col: 0,
    deps: [],
    imports: [],
  });
  const spec = {
    entries: [
      { name: 'e1', module: 'src/e1.js', usedExports: ['*'] },
      { name: 'e2', module: 'src/e2.js', usedExports: ['*'] },
    ],
    splitConfig: { minChunks: 2, minSize: 100 },
    modules: {
      'src/lib.js': {
        sideEffects: false,
        symbols: { a: libSym(0), b: libSym(1) },
        exports: { a: 'a', b: 'b' },
      },
      'src/e1.js': {
        sideEffects: false,
        symbols: { start: { code: 'function e1(){a();}', line: 1, col: 0, deps: [], imports: [{ from: 'src/lib.js', imported: 'a' }] } },
        exports: { start: 'start' },
      },
      'src/e2.js': {
        sideEffects: false,
        symbols: { start: { code: 'function e2(){b();}', line: 1, col: 0, deps: [], imports: [{ from: 'src/lib.js', imported: 'b' }] } },
        exports: { start: 'start' },
      },
    },
  };
  const r = bundleSpec(spec);
  const shared = r.chunks.find((c) => c.kind === 'shared');
  assert.ok(shared, 'shared chunk must exist');
  assert.equal(shared.name, 'shared');
  assert.deepEqual(shared.modules, ['src/lib.js']);
  for (const c of r.chunks.filter((c) => c.kind === 'entry')) {
    assert.ok(!c.modules.includes('src/lib.js'));
  }
  // ordering: shared before entries
  assert.equal(r.chunks[0].kind, 'shared');
});

test('modules below minSize stay in entry chunks instead of shared', () => {
  const spec = {
    entries: [
      { name: 'e1', module: 'src/e1.js', usedExports: ['*'] },
      { name: 'e2', module: 'src/e2.js', usedExports: ['*'] },
    ],
    splitConfig: { minChunks: 2, minSize: 1000 },
    modules: {
      'src/lib.js': {
        sideEffects: false,
        symbols: { a: { code: 'var a=1;', line: 1, col: 0, deps: [], imports: [] } },
        exports: { a: 'a' },
      },
      'src/e1.js': {
        sideEffects: false,
        symbols: { s: { code: 'var s=a;', line: 1, col: 0, deps: [], imports: [{ from: 'src/lib.js', imported: 'a' }] } },
        exports: { s: 's' },
      },
      'src/e2.js': {
        sideEffects: false,
        symbols: { s: { code: 'var t=a;', line: 1, col: 0, deps: [], imports: [{ from: 'src/lib.js', imported: 'a' }] } },
        exports: { s: 's' },
      },
    },
  };
  const r = bundleSpec(spec);
  assert.ok(!r.chunks.some((c) => c.kind === 'shared'));
});

test('async chunks exclude shared and owning entry modules', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['*'] }],
    splitConfig: { minChunks: 2, minSize: 100 },
    modules: {
      'src/main.js': {
        sideEffects: false,
        symbols: {
          boot: {
            code: 'function boot(){return common();}',
            line: 1,
            col: 0,
            deps: [],
            imports: [{ from: 'src/common.js', imported: 'c' }],
          },
        },
        exports: { boot: 'boot' },
        dynamicImports: [{ chunkName: 'lazy', from: 'src/lazy.js', imported: 'load' }],
      },
      'src/common.js': {
        sideEffects: false,
        symbols: { c: { code: 'function common(){return 1;}', line: 1, col: 0, deps: [], imports: [] } },
        exports: { c: 'c' },
      },
      'src/lazy.js': {
        sideEffects: false,
        symbols: {
          load: {
            code: 'async function load(){return common()+privateLazy();}',
            line: 4,
            col: 0,
            deps: ['p'],
            imports: [{ from: 'src/common.js', imported: 'c' }],
          },
          p: { code: 'function privateLazy(){return 2;}', line: 5, col: 2, deps: [], imports: [] },
        },
        exports: { load: 'load' },
      },
    },
  };
  const r = bundleSpec(spec);
  const lazy = r.chunks.find((c) => c.kind === 'async');
  assert.ok(lazy);
  assert.equal(lazy.name, 'lazy');
  assert.deepEqual(lazy.modules, ['src/lazy.js']);
  const entry = r.chunks.find((c) => c.kind === 'entry');
  assert.ok(entry.modules.includes('src/common.js'));
  assert.ok(!entry.modules.includes('src/lazy.js'));
  // dead symbol inside lazy module shaken out
  assert.equal(r.kept_symbols, 4);
});

test('cyclic dependencies converge with deterministic DFS post-order', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/a.js', usedExports: ['a'] }],
    modules: {
      'src/a.js': {
        sideEffects: false,
        symbols: { a: { code: 'const a=1;', line: 1, col: 0, deps: [], imports: [{ from: 'src/b.js', imported: 'b' }] } },
        exports: { a: 'a' },
      },
      'src/b.js': {
        sideEffects: false,
        symbols: { b: { code: 'const b=2;', line: 1, col: 0, deps: [], imports: [{ from: 'src/c.js', imported: 'c' }] } },
        exports: { b: 'b' },
      },
      'src/c.js': {
        sideEffects: false,
        symbols: { c: { code: 'const c=3;', line: 1, col: 0, deps: [], imports: [{ from: 'src/a.js', imported: 'a' }] } },
        exports: { c: 'c' },
      },
    },
  };
  const r1 = JSON.stringify(bundleSpec(spec));
  const r2 = JSON.stringify(bundleSpec(spec));
  assert.equal(r1, r2);
  const r = JSON.parse(r1);
  const entry = r.chunks.find((c) => c.kind === 'entry');
  // post-order: deepest dependency first -> c, b, a
  assert.deepEqual(entry.modules, ['src/c.js', 'src/b.js', 'src/a.js']);
});

test('sourcemap v3 mappings reverse to exact original source/line/col', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/main.js', usedExports: ['run'] }],
    modules: {
      'src/main.js': {
        sideEffects: true,
        sideEffectCode: { code: '// side effect', line: 2, col: 4 },
        symbols: {
          run: { code: 'function run(){return deep();}', line: 7, col: 2, deps: [], imports: [{ from: 'src/deep.js', imported: 'd' }] },
          dead: { code: 'const dead=0;', line: 9, col: 0, deps: [], imports: [] },
        },
        exports: { run: 'run' },
      },
      'src/deep.js': {
        sideEffects: false,
        symbols: { d: { code: 'function deep(){return 9;}', line: 13, col: 6, deps: [], imports: [] } },
        exports: { d: 'd' },
      },
    },
  };
  const r = bundleSpec(spec);
  for (const chunk of r.chunks) {
    assert.equal(chunk.sourcemap.version, 3);
    const decoded = decodeMappings(chunk.sourcemap.mappings);
    const lines = chunk.code.split('\n');
    assert.equal(decoded.length, lines.length);
    const expect = [];
    for (const modName of chunk.modules) {
      const mod = spec.modules[modName];
      if (mod.sideEffectCode) expect.push([modName, mod.sideEffectCode.line - 1, mod.sideEffectCode.col]);
      for (const symName of Object.keys(mod.symbols || {}).sort()) {
        if (chunk.code.includes(mod.symbols[symName].code)) {
          expect.push([modName, mod.symbols[symName].line - 1, mod.symbols[symName].col]);
        }
      }
    }
    for (let i = 0; i < decoded.length; i++) {
      assert.equal(decoded[i].length, 1);
      const [genCol, sourceIdx, origLine, origCol] = decoded[i][0];
      assert.equal(genCol, 0);
      const [source, line0, col] = expect[i];
      assert.equal(chunk.sourcemap.sources[sourceIdx], source);
      assert.equal(origLine, line0);
      assert.equal(origCol, col);
    }
  }
});

test('checksum is 16 lowercase hex and deterministic', () => {
  const spec = {
    entries: [{ name: 'app', module: 'src/a.js', usedExports: ['run'] }],
    modules: {
      'src/a.js': {
        sideEffects: false,
        symbols: { run: { code: 'function run(){}', line: 1, col: 0, deps: [], imports: [] } },
        exports: { run: 'run' },
      },
    },
  };
  const r1 = bundleSpec(spec);
  const r2 = bundleSpec(spec);
  assert.match(r1.checksum, /^[0-9a-f]{16}$/);
  assert.equal(r1.checksum, r2.checksum);
});

test('CLI rejects invalid inputs with INVALID and exit code 1', () => {
  const validModule = {
    'a.js': {
      symbols: { x: { code: 'var x=1;', line: 1, col: 0, deps: [], imports: [] } },
      exports: { x: 'x' },
    },
  };
  const cases = [
    { label: 'broken json', raw: '{not json' },
    { label: 'empty entries', spec: { entries: [], modules: validModule } },
    { label: 'empty modules', spec: { entries: [{ name: 'e', module: 'a.js', usedExports: ['x'] }], modules: {} } },
    { label: 'missing entry module', spec: { entries: [{ name: 'e', module: 'nope.js', usedExports: ['x'] }], modules: validModule } },
    { label: 'unknown import module', spec: {
      entries: [{ name: 'e', module: 'a.js', usedExports: ['x'] }],
      modules: { 'a.js': { symbols: { x: { code: 'var x=1;', line: 1, col: 0, deps: [], imports: [{ from: 'ghost.js', imported: 'g' }] } }, exports: { x: 'x' } } },
    } },
    { label: 'unknown local dep', spec: {
      entries: [{ name: 'e', module: 'a.js', usedExports: ['x'] }],
      modules: { 'a.js': { symbols: { x: { code: 'var x=1;', line: 1, col: 0, deps: ['ghost'], imports: [] } }, exports: { x: 'x' } } },
    } },
    { label: 'bad minChunks', spec: {
      entries: [{ name: 'e', module: 'a.js', usedExports: ['x'] }],
      splitConfig: { minChunks: 1 },
      modules: validModule,
    } },
    { label: 'negative minSize', spec: {
      entries: [{ name: 'e', module: 'a.js', usedExports: ['x'] }],
      splitConfig: { minSize: -1 },
      modules: validModule,
    } },
    { label: 'unknown requested export', spec: {
      entries: [{ name: 'e', module: 'a.js', usedExports: ['missing'] }],
      modules: validModule,
    } },
  ];
  for (const c of cases) {
    const input = c.raw !== undefined ? c.raw : JSON.stringify(c.spec);
    const td = fs.mkdtempSync(path.join(os.tmpdir(), 'bg-'));
    try {
      const p = path.join(td, 'spec.json');
      fs.writeFileSync(p, input);
      let stdout = '';
      let code = 0;
      try {
        stdout = execFileSync(process.execPath, [BIN, 'bundle', p], { cwd: ROOT, encoding: 'utf8' });
      } catch (err) {
        stdout = err.stdout ? err.stdout.toString() : '';
        code = err.status || 1;
      }
      assert.equal(code, 1, c.label + ' should exit 1');
      assert.deepEqual(JSON.parse(stdout.trim()), { ok: false, error: 'INVALID' }, c.label);
    } finally {
      fs.rmSync(td, { recursive: true, force: true });
    }
  }

  // Structural CLI failures (no readable spec file / bad command / extra args).
  const cliCases = [
    ['bundle', '/no/such/file.json'],
    ['frobnicate'],
    ['bundle', 'spec.json', 'extra'],
    ['bench', 'extra'],
  ];
  for (const args of cliCases) {
    const res = runCli(args);
    assert.equal(res.code, 1, args.join(' ') + ' should exit 1');
    assert.deepEqual(JSON.parse(res.stdout), { ok: false, error: 'INVALID' }, args.join(' '));
  }
});

test('bench command meets quality, determinism and resource targets', () => {
  const out = execFileSync(process.execPath, [BIN, 'bench'], { cwd: ROOT, encoding: 'utf8' }).trim();
  const r = JSON.parse(out);
  assert.equal(r.ok, true);
  assert.equal(r.modules, 3000);
  assert.ok(r.shaken_ratio >= 0.45, 'shaken_ratio=' + r.shaken_ratio);
  assert.equal(r.duplicate_shared, 0);
  assert.ok(r.sourcemap_checked >= 1000);
  assert.equal(r.sourcemap_errors, 0);
  assert.match(r.checksum, /^[0-9a-f]{16}$/);
  assert.ok(r.seconds <= 0.45, 'seconds=' + r.seconds);
  assert.ok(r.peak_rss_bytes <= 128 * 1024 * 1024, 'rss=' + r.peak_rss_bytes);
  const second = JSON.parse(execFileSync(process.execPath, [BIN, 'bench'], { cwd: ROOT, encoding: 'utf8' }).trim());
  assert.equal(second.checksum, r.checksum);
});

