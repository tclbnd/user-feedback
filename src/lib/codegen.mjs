// Chunk code emission and standard SourceMap v3 generation.

import { encodeSegment } from './vlq.mjs';

const SIDE_EFFECT_KEY = '\u0001sideEffect\u0001';
const RETAINED_KEY = '\u0001retained\u0001';

// Emit one chunk from its ordered module list and the global liveness map.
// Statement order per module: sideEffectCode first, then live symbols sorted
// lexicographically by symbol name.
export function emitChunk(name, kind, orderedModules, graph, live) {
  const modules = graph.modules;
  const lines = [];
  const lineMeta = []; // { source, line0Based, col } per generated line
  const sources = [];
  const sourceIndex = new Map();

  const addSource = (source) => {
    let idx = sourceIndex.get(source);
    if (idx === undefined) {
      idx = sources.length;
      sourceIndex.set(source, idx);
      sources.push(source);
    }
    return idx;
  };

  const emittedModules = [];
  for (const modName of orderedModules) {
    const mod = modules[modName];
    const liveSet = live.get(modName);
    if (!liveSet || liveSet.size === 0) continue;
    const lineCountBefore = lines.length;
    if (liveSet.has(SIDE_EFFECT_KEY) && mod.sideEffectCode) {
      addSource(modName);
      lines.push(mod.sideEffectCode.code);
      lineMeta.push({ source: modName, line0Based: mod.sideEffectCode.line - 1, col: mod.sideEffectCode.col });
    }
    const symNames = [];
    for (const symName of liveSet) {
      if (symName !== SIDE_EFFECT_KEY && symName !== RETAINED_KEY) symNames.push(symName);
    }
    symNames.sort();
    for (const symName of symNames) {
      const sym = mod.symbols[symName];
      addSource(modName);
      lines.push(sym.code);
      lineMeta.push({ source: modName, line0Based: sym.line - 1, col: sym.col });
    }
    // A module that contributes no emitted statements is not a chunk member:
    // it has no code line and therefore no sourcemap segment to anchor it.
    if (lines.length !== lineCountBefore) emittedModules.push(modName);
  }

  // Build VLQ mappings with running deltas across the whole chunk.
  const mappingParts = [];
  let prevSourceIdx = 0;
  let prevOrigLine = 0;
  let prevOrigCol = 0;
  for (let i = 0; i < lineMeta.length; i++) {
    const meta = lineMeta[i];
    const sourceIdx = sourceIndex.get(meta.source);
    const seg = encodeSegment(
      sourceIdx - prevSourceIdx,
      meta.line0Based - prevOrigLine,
      meta.col - prevOrigCol
    );
    mappingParts.push(seg);
    prevSourceIdx = sourceIdx;
    prevOrigLine = meta.line0Based;
    prevOrigCol = meta.col;
  }

  const code = lines.join('\n');
  return {
    name,
    kind,
    modules: emittedModules,
    bytes: Buffer.byteLength(code, 'utf8'),
    code,
    sourcemap: {
      version: 3,
      sources,
      mappings: mappingParts.join(';'),
    },
    lineMeta,
  };
}
