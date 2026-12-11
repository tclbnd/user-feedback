// Built-in stress harness: a deterministic 3000-module front-end graph with
// four synchronous entries, eight async lazy boundaries, cyclic dependencies
// and substantial unreachable dead code.

import { bundleSpec } from './bundle.mjs';
import { decodeMappings } from './vlq.mjs';

const MODULE_COUNT = 3000;
const ENTRY_COUNT = 4;
const SHARED_COUNT = 1200;
const FEATURE_COUNT = 200;
const DEAD_COUNT = 1531; // 1200 + 1 bootstrap + 200 + 64 + 4 + 1531 === 3000
const ASYNC_GROUPS = 8;
const ASYNC_PER_GROUP = 8;
const ASYNC_COUNT = ASYNC_GROUPS * ASYNC_PER_GROUP; // 64

const LIVE_CODE = 'const v%IDX%=/*%TAG%*/%PAYLOAD%;export default v%IDX%;' + 'z'.repeat(24);
const DEAD_CODE = 'function dead%IDX%(){return %PAYLOAD%;}';

function pad(n, width) {
  let s = String(n);
  while (s.length < width) s = '0' + s;
  return s;
}

function makeLiveCode(idx, tag) {
  const payload = 100000 + ((idx * 7919) % 899981);
  return LIVE_CODE.split('%IDX%').join(String(idx)).split('%TAG%').join(tag).split('%PAYLOAD%').join(String(payload));
}

function makeDeadCode(idx) {
  const payload = 900000 + ((idx * 104729) % 99991);
  return DEAD_CODE.split('%IDX%').join(String(idx)).split('%PAYLOAD%').join(String(payload));
}

export function buildBenchSpec() {
  const modules = {};
  const sharedNames = [];
  for (let i = 0; i < SHARED_COUNT; i++) {
    const name = 'src/lib/s' + pad(i, 4) + '.js';
    sharedNames.push(name);
    // Uniform shared chain: every live symbol pulls the predecessor's u0,
    // so one activated link propagates liveness through the entire prefix.
    // Sparse forward links, a 3-module cycle and head/tail anchors exercise
    // cyclic convergence and make the chain one strongly reachable component.
    const u0imports = [];
    const u0deps = ['u1'];
    const u1imports = [];
    const u1deps = ['u0'];
    if (i > 0) {
      u0imports.push({ from: sharedNames[i - 1], imported: 'u0' });
      u1imports.push({ from: sharedNames[i - 1], imported: 'u0' });
    }
    if (i + 3 < SHARED_COUNT && i % 37 === 0) {
      u1imports.push({ from: 'src/lib/s' + pad(i + 3, 4) + '.js', imported: 'u1' });
    }
    modules[name] = {
      sideEffects: false,
      symbols: {
        u0: { code: makeLiveCode(i, 'u0'), line: 1, col: 0, deps: u0deps, imports: u0imports },
        u1: { code: makeLiveCode(i, 'u1'), line: 2, col: 2, deps: u1deps, imports: u1imports },
        d0: { code: makeDeadCode(i), line: 3, col: 4, deps: [], imports: [] },
        d1: { code: makeDeadCode(i + 70000), line: 4, col: 6, deps: ['d0'], imports: [] },
      },
      exports: { u0: 'u0', u1: 'u1' },
    };
  }
  // Deliberate 3-module cycle: s0002 -> s0000.
  modules[sharedNames[2]].symbols.u1.imports.push({ from: sharedNames[0], imported: 'u0' });
  // Head anchor reaches the tail so every chain link (and both of its live
  // symbols) is reachable from any single entry request.
  modules[sharedNames[0]].symbols.u0.imports.push({
    from: sharedNames[SHARED_COUNT - 1],
    imported: 'u0',
  });

  // Side-effect-only shared module (retained via sideEffectImports, no symbols used).
  const sideEffectName = 'src/lib/bootstrap.js';
  modules[sideEffectName] = {
    sideEffects: true,
    sideEffectCode: { code: 'globalThis.__BOOTSTRAP__="ready";' + 'x'.repeat(140), line: 1, col: 0 },
    sideEffectImports: [sharedNames[0]],
    symbols: {
      unused: { code: 'const unused=42;', line: 2, col: 0, deps: [], imports: [] },
    },
  };

  // Feature modules, grouped under the four entries.
  const featureNames = [];
  for (let i = 0; i < FEATURE_COUNT; i++) {
    const group = i % ENTRY_COUNT;
    const name = 'src/feature/f' + pad(i, 4) + '.js';
    featureNames.push(name);
    const libIdx = (i * 13) % SHARED_COUNT;
    const libName = sharedNames[libIdx];
    modules[name] = {
      sideEffects: false,
      symbols: {
        run: {
          code: 'function run' + i + '(){return lib' + i + '();}',
          line: 1 + (i % 5),
          col: i % 8,
          deps: [],
          imports: [{ from: libName, imported: 'u1' }],
        },
        ghost: { code: 'const ghost' + i + '=null;', line: 9, col: 2, deps: [], imports: [] },
      },
      exports: { run: 'run' },
    };
  }

  // Async lazy modules, eight disjoint boundaries; each boundary roots a
  // forward chain so the whole group is lazy-reachable from one dynamic import.
  const asyncNames = [];
  for (let g = 0; g < ASYNC_GROUPS; g++) {
    for (let j = 0; j < ASYNC_PER_GROUP; j++) {
      const idx = g * ASYNC_PER_GROUP + j;
      const name = 'src/async/l' + pad(idx, 3) + '.js';
      asyncNames.push(name);
      const imports = [];
      const deps = [];
      if (j > 0) {
        imports.push({ from: asyncNames[idx - 1], imported: 'load' });
        deps.push('load');
      }
      if (j + 1 < ASYNC_PER_GROUP) {
        imports.push({ from: 'src/async/l' + pad(idx + 1, 3) + '.js', imported: 'load' });
        deps.push('load');
      }
      modules[name] = {
        sideEffects: false,
        symbols: {
          load: {
            code: 'async function load' + idx + '(){return ' + idx + ';}',
            line: 1,
            col: 0,
            deps: deps.slice(),
            imports: imports.slice(),
          },
          trash: { code: 'const trash' + idx + '=1/' + (idx + 1) + ';', line: 5, col: 3, deps: [], imports: [] },
        },
        exports: { load: 'load' },
      };
    }
  }

  // Four synchronous entries; each owns two async boundaries (eight total),
  // pulls the bootstrap side effects and a deterministic slice of features.
  const entries = [];
  for (let g = 0; g < ENTRY_COUNT; g++) {
    const name = 'src/entry/e' + g + '.js';
    const dynamicImports = [
      { chunkName: 'lazy' + (2 * g), from: asyncNames[2 * g * ASYNC_PER_GROUP], imported: 'load' },
      { chunkName: 'lazy' + (2 * g + 1), from: asyncNames[(2 * g + 1) * ASYNC_PER_GROUP], imported: 'load' },
    ];
    const featureImports = [];
    for (let i = g; i < FEATURE_COUNT; i += ENTRY_COUNT) {
      featureImports.push({ from: featureNames[i], imported: 'run' });
    }
    modules[name] = {
      sideEffects: true,
      sideEffectCode: { code: 'console.log("entry' + g + '");' + 'y'.repeat(120), line: 1, col: 0 },
      sideEffectImports: [sideEffectName],
      symbols: {
        start: {
          code: 'function start' + g + '(){bootstrap' + g + '();}',
          line: 2,
          col: 0,
          deps: [],
          imports: featureImports,
        },
      },
      exports: { start: 'start' },
      dynamicImports,
    };
    entries.push({ name: 'entry' + g, module: name, usedExports: ['*'] });
  }

  // Dead modules: never referenced from anywhere.
  for (let i = 0; i < DEAD_COUNT; i++) {
    const name = 'src/dead/z' + pad(i, 4) + '.js';
    modules[name] = {
      sideEffects: false,
      symbols: {
        a: { code: makeDeadCode(i + 80000), line: 1, col: 0, deps: [], imports: [] },
        b: { code: makeDeadCode(i + 90000), line: 2, col: 0, deps: ['a'], imports: [] },
      },
      exports: { a: 'a', b: 'b' },
    };
  }

  return {
    entries,
    splitConfig: { minChunks: 2, minSize: 100 },
    modules,
  };
}

function verifySourceMaps(result, spec) {
  let checked = 0;
  let errors = 0;
  for (const chunk of result.chunks) {
    const generatedLines = chunk.code.length === 0 ? 0 : chunk.code.split('\n').length;
    let decoded;
    try {
      decoded = decodeMappings(chunk.sourcemap.mappings);
    } catch {
      errors++;
      continue;
    }
    if (decoded.length !== generatedLines) {
      errors++;
      continue;
    }
    // Reconstruct expected (source, line, col) per emitted line independently.
    const expected = [];
    for (const modName of chunk.modules) {
      const mod = spec.modules[modName];
      if (mod.sideEffectCode) {
        expected.push([modName, mod.sideEffectCode.line - 1, mod.sideEffectCode.col]);
      }
      const liveSyms = Object.keys(mod.symbols || {}).filter((s) =>
        chunk.code.includes(mod.symbols[s].code)
      ).sort();
      for (const s of liveSyms) {
        expected.push([modName, mod.symbols[s].line - 1, mod.symbols[s].col]);
      }
    }
    if (expected.length !== generatedLines) {
      errors++;
      continue;
    }
    for (let i = 0; i < decoded.length; i++) {
      const segments = decoded[i];
      if (segments.length !== 1) {
        errors++;
        continue;
      }
      const [genCol, sourceIdx, origLine, origCol] = segments[0];
      const [source, line0, col] = expected[i];
      if (
        genCol !== 0 ||
        chunk.sourcemap.sources[sourceIdx] !== source ||
        origLine !== line0 ||
        origCol !== col
      ) {
        errors++;
        continue;
      }
      checked++;
    }
  }
  return { checked, errors };
}

function verifyNoSharedDuplication(result) {
  const shared = result.chunks.find((c) => c.kind === 'shared');
  if (!shared) return { sharedCount: 0, duplicates: 0 };
  const sharedModules = new Set(shared.modules);
  let duplicates = 0;
  for (const chunk of result.chunks) {
    if (chunk.kind === 'shared') continue;
    for (const m of chunk.modules) {
      if (sharedModules.has(m)) duplicates++;
    }
  }
  return { sharedCount: shared.modules.length, duplicates };
}

// Every kept module must appear in exactly one chunk; chunk module lists must
// be internally unique and every sourcemap source must reference a chunk member.
function verifyChunkIntegrity(result) {
  const seenModules = new Set();
  let collisions = 0;
  let sourceErrors = 0;
  for (const chunk of result.chunks) {
    const localSeen = new Set();
    for (const m of chunk.modules) {
      if (localSeen.has(m) || seenModules.has(m)) collisions++;
      localSeen.add(m);
      seenModules.add(m);
    }
    const memberSet = new Set(chunk.modules);
    for (const source of chunk.sourcemap.sources) {
      if (!memberSet.has(source)) sourceErrors++;
    }
  }
  return { collisions, sourceErrors };
}

export function runBenchmark() {
  const spec = buildBenchSpec();
  const t0 = process.hrtime.bigint();
  const first = bundleSpec(spec);
  const second = bundleSpec(spec);
  const t1 = process.hrtime.bigint();
  const seconds = Number(t1 - t0) / 1e9;

  const deterministic = first.checksum === second.checksum;
  const mapCheck = verifySourceMaps(first, spec);
  const sharedCheck = verifyNoSharedDuplication(first);
  const integrity = verifyChunkIntegrity(first);
  const rss =
    typeof process.resourceUsage === 'function'
      ? process.resourceUsage().maxRSS * 1024
      : process.memoryUsage().rss;

  return {
    ok:
      deterministic &&
      mapCheck.errors === 0 &&
      sharedCheck.duplicates === 0 &&
      integrity.collisions === 0 &&
      integrity.sourceErrors === 0,
    modules: MODULE_COUNT,
    total_symbols: first.total_symbols,
    kept_symbols: first.kept_symbols,
    shaken_ratio: first.shaken_ratio,
    shared_modules: sharedCheck.sharedCount,
    duplicate_shared: sharedCheck.duplicates,
    sourcemap_checked: mapCheck.checked,
    sourcemap_errors: mapCheck.errors,
    checksum: first.checksum,
    seconds,
    peak_rss_bytes: rss,
  };
}
