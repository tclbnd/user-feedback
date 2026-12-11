// Top-level orchestration: validate -> reachability (tree shaking) ->
// shared/entry/async chunk splitting -> code emission -> deterministic checksum.

import { validateSpec, InvalidSpecError } from './validate.mjs';
import { buildGraph, computeReachability, reachableModules, dfsPostOrder } from './graph.mjs';
import { emitChunk } from './codegen.mjs';
import { fnv1aHex } from './checksum.mjs';

const SIDE_EFFECT_KEY = '\u0001sideEffect\u0001';
const RETAINED_KEY = '\u0001retained\u0001';
const KIND_RANK = { shared: 0, entry: 1, async: 2 };

function keptSize(graph, modName, liveSet) {
  let bytes = 0;
  const mod = graph.modules[modName];
  if (liveSet.has(SIDE_EFFECT_KEY) && mod.sideEffectCode) {
    bytes += Buffer.byteLength(mod.sideEffectCode.code, 'utf8');
  }
  const symNames = [];
  for (const s of liveSet) if (s !== SIDE_EFFECT_KEY && s !== RETAINED_KEY) symNames.push(s);
  symNames.sort();
  for (const s of symNames) bytes += Buffer.byteLength(mod.symbols[s].code, 'utf8');
  return bytes;
}

function canonicalChunks(chunks) {
  // Stable JSON shape used for checksum input and CLI output; internal
  // per-line metadata is never serialized.
  return chunks.map((c) => ({
    name: c.name,
    kind: c.kind,
    modules: c.modules,
    bytes: c.bytes,
    code: c.code,
    sourcemap: c.sourcemap,
  }));
}

export function bundleSpec(spec) {
  const { minChunks, minSize } = validateSpec(spec);
  const graph = buildGraph(spec);
  const modules = graph.modules;
  const entryModuleSet = new Set(spec.entries.map((e) => e.module));

  // 1. Global reachability from every synchronous entry seed.
  const seeds = [];
  for (const e of spec.entries) {
    for (const used of e.usedExports) seeds.push({ t: 'req', mod: e.module, name: used });
  }
  const globalState = computeReachability(graph, seeds);
  const live = globalState.live;
  const reached = globalState.reached;

  // Kept modules: reached modules that retain either live symbols or side effects.
  const kept = new Set();
  for (const modName of reached) {
    const set = live.get(modName);
    if (set && set.size > 0) kept.add(modName);
  }

  // Symbol accounting across the whole input graph.
  let totalSymbols = 0;
  for (const modName of graph.names) {
    totalSymbols += Object.keys(modules[modName].symbols || {}).length;
  }
  let keptSymbols = 0;
  for (const modName of kept) {
    const set = live.get(modName);
    for (const s of set) if (s !== SIDE_EFFECT_KEY && s !== RETAINED_KEY) keptSymbols++;
  }
  const removedSymbols = totalSymbols - keptSymbols;
  const shakenRatio = totalSymbols === 0 ? 0 : removedSymbols / totalSymbols;

  // 2. Per-entry synchronous reachability for the shared-chunk threshold.
  const entryReach = new Map();
  for (const e of spec.entries) {
    entryReach.set(e.name, reachableModules(graph, [e.module]));
  }
  const chunkCount = new Map();
  for (const set of entryReach.values()) {
    for (const modName of set) chunkCount.set(modName, (chunkCount.get(modName) || 0) + 1);
  }

  // 3. Shared chunk: non-entry modules meeting both thresholds.
  const sharedSet = new Set();
  for (const modName of kept) {
    if (entryModuleSet.has(modName)) continue;
    const count = chunkCount.get(modName) || 0;
    if (count < minChunks) continue;
    const size = keptSize(graph, modName, live.get(modName));
    if (size >= minSize) sharedSet.add(modName);
  }

  // 4. Entry chunks: each entry's reachable kept modules minus shared ones.
  const entryChunkSets = new Map();
  const entryChunkModules = new Map();
  for (const e of spec.entries) {
    const set = new Set();
    const reach = entryReach.get(e.name);
    for (const modName of reach) {
      if (kept.has(modName) && !sharedSet.has(modName)) set.add(modName);
    }
    entryChunkSets.set(e.name, set);
    entryChunkModules.set(
      e.name,
      dfsPostOrder(graph, set, [e.module])
    );
  }

  // 5. Async chunks: per dynamic boundary, excluding shared and every entry chunk.
  const syncCovered = new Set(sharedSet);
  for (const set of entryChunkSets.values()) {
    for (const m of set) syncCovered.add(m);
  }
  const asyncChunkSets = new Map();
  for (const [chunkName, requests] of globalState.async) {
    const roots = requests.map((r) => r.from);
    const reach = reachableModules(graph, roots);
    const set = new Set();
    for (const modName of reach) {
      if (kept.has(modName) && !syncCovered.has(modName)) set.add(modName);
    }
    if (set.size === 0) continue;
    asyncChunkSets.set(chunkName, { set, roots: [...new Set(roots)].sort() });
  }

  // 6. Emit chunks in the required deterministic ordering.
  const chunks = [];
  if (sharedSet.size > 0) {
    const ordered = dfsPostOrder(graph, sharedSet, graph.names);
    chunks.push(emitChunk('shared', 'shared', ordered, graph, live));
  }
  for (const e of spec.entries) {
    chunks.push(emitChunk(e.name, 'entry', entryChunkModules.get(e.name), graph, live));
  }
  for (const chunkName of [...asyncChunkSets.keys()].sort()) {
    const info = asyncChunkSets.get(chunkName);
    const ordered = dfsPostOrder(graph, info.set, info.roots);
    chunks.push(emitChunk(chunkName, 'async', ordered, graph, live));
  }
  chunks.sort((a, b) => {
    const r = KIND_RANK[a.kind] - KIND_RANK[b.kind];
    return r !== 0 ? r : (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  });

  const checksum = fnv1aHex(JSON.stringify(canonicalChunks(chunks)));
  const outputChunks = chunks.map((c) => {
    const { lineMeta, ...publicChunk } = c;
    return publicChunk;
  });

  return {
    ok: true,
    total_symbols: totalSymbols,
    kept_symbols: keptSymbols,
    removed_symbols: removedSymbols,
    shaken_ratio: shakenRatio,
    chunks: outputChunks,
    checksum,
  };
}

export { InvalidSpecError };
