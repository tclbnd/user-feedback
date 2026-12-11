// Module graph construction, symbol-level reachability (tree shaking),
// side-effect retention, async boundary collection and deterministic ordering.

import { InvalidSpecError } from './validate.mjs';

function fail(message) {
  throw new InvalidSpecError(message);
}

// Build lookup-friendly adjacency over the validated module map.
export function buildGraph(spec) {
  const modules = spec.modules;
  const names = Object.keys(modules).sort();
  // Synchronous module-level edges (imports / re-exports / exportAll / sideEffectImports).
  const syncEdges = new Map();
  for (const name of names) {
    const mod = modules[name];
    const edgeSet = new Set();
    for (const sym of Object.values(mod.symbols || {})) {
      for (const imp of sym.imports || []) edgeSet.add(imp.from);
    }
    const sec = mod.sideEffectCode;
    if (sec) {
      for (const imp of sec.imports || []) edgeSet.add(imp.from);
    }
    for (const target of Object.values(mod.exports || {})) {
      if (typeof target !== 'string') edgeSet.add(target.from);
    }
    for (const src of mod.exportAll || []) edgeSet.add(src);
    for (const src of mod.sideEffectImports || []) edgeSet.add(src);
    syncEdges.set(name, [...edgeSet].sort());
  }
  return { modules, names, syncEdges };
}

// Resolve an export name of module `modName` to either:
//   { kind: 'local', module, symbol }
//   { kind: 'missing' }
// Cycle-safe: explicit exports shadow exportAll; exportAll wins in declared order.
function resolveExport(graph, modName, want, seen) {
  const key = modName + '\u0000' + want;
  if (seen.has(key)) return { kind: 'missing' };
  seen.add(key);
  const mod = graph.modules[modName];
  const explicit = mod.exports && mod.exports[want];
  if (explicit !== undefined) {
    if (typeof explicit === 'string') {
      return { kind: 'local', module: modName, symbol: explicit };
    }
    return resolveExport(graph, explicit.from, explicit.imported, seen);
  }
  for (const src of mod.exportAll || []) {
    const r = resolveExport(graph, src, want, seen);
    if (r.kind === 'local') return r;
  }
  return { kind: 'missing' };
}

// Compute symbol liveness starting from a set of seed requests.
// Request shapes:
//   { t: 'req',  mod, name }     named export request (name === '*' means namespace)
//   { t: 'loc',  mod, sym }      local symbol activation
//   { t: 'se',   mod }           bare side-effect import (module reachability only)
// Returns { live: Map<mod, Set<sym>>, reached: Set<mod>, async: Map<chunkName, [{from, imported}]> }
export function computeReachability(graph, seeds) {
  const { modules } = graph;
  const live = new Map();
  const reached = new Set();
  const asyncChunks = new Map();
  const queue = [];
  let head = 0;
  for (const s of seeds) queue.push(s);

  const activateModule = (modName) => {
    if (reached.has(modName)) return;
    reached.add(modName);
    const mod = modules[modName];
    let set = live.get(modName);
    if (!set) {
      set = new Set();
      live.set(modName, set);
    }
    // Modules declaring top-level side effects are always retained when
    // reachable, even when no symbol is imported. Concrete side-effect code
    // is activated as its own work item, so its declared dependencies are
    // traversed exactly once regardless of activation ordering.
    if (mod.sideEffects === true || mod.sideEffectCode) {
      if (mod.sideEffectCode) {
        if (!set.has('\u0001sideEffect\u0001')) {
          set.add('\u0001sideEffect\u0001');
          queue.push({ t: 'loc', mod: modName, sym: '\u0001sideEffect\u0001', sideEffect: true });
        }
      } else {
        set.add('\u0001retained\u0001');
      }
    }
    for (const src of mod.sideEffectImports || []) queue.push({ t: 'se', mod: src });
    for (const dyn of mod.dynamicImports || []) {
      if (!asyncChunks.has(dyn.chunkName)) asyncChunks.set(dyn.chunkName, []);
      asyncChunks.get(dyn.chunkName).push({ from: dyn.from, imported: dyn.imported });
      // The lazy boundary is part of this graph's reachability: its requested
      // exports are shaken exactly like synchronous imports, but the modules
      // end up in a separate async chunk during splitting.
      queue.push({ t: 'req', mod: dyn.from, name: dyn.imported });
    }
  };

  const activatedLocals = new Set();

  const activateLocal = (modName, symName, sideEffect) => {
    const dedupKey = modName + '\u0000' + symName;
    if (activatedLocals.has(dedupKey)) return;
    activatedLocals.add(dedupKey);
    let set = live.get(modName);
    if (!set) {
      set = new Set();
      live.set(modName, set);
    }
    set.add(symName);
    const mod = modules[modName];
    const node = sideEffect ? mod.sideEffectCode : mod.symbols[symName];
    for (const d of node.deps || []) queue.push({ t: 'loc', mod: modName, sym: d });
    for (const imp of node.imports || []) queue.push({ t: 'req', mod: imp.from, name: imp.imported });
  };

  while (head < queue.length) {
    const item = queue[head++];
    if (item.t === 'se') {
      activateModule(item.mod);
      continue;
    }
    activateModule(item.mod);
    if (item.t === 'loc') {
      activateLocal(item.mod, item.sym, !!item.sideEffect);
      continue;
    }
    const mod = modules[item.mod];
    if (item.name === '*') {
      // Namespace import: every explicit / re-exported symbol becomes live.
      for (const exportName of Object.keys(mod.exports || {})) {
        queue.push({ t: 'req', mod: item.mod, name: exportName });
      }
      for (const src of mod.exportAll || []) {
        queue.push({ t: 'se', mod: src });
        for (const exportName of Object.keys(modules[src].exports || {})) {
          queue.push({ t: 'req', mod: src, name: exportName });
        }
      }
      continue;
    }
    const resolved = resolveExport(graph, item.mod, item.name, new Set());
    if (resolved.kind === 'missing') {
      fail('requested export "' + item.name + '" is not exported by module ' + item.mod);
    }
    queue.push({ t: 'loc', mod: resolved.module, sym: resolved.symbol });
  }

  return { live, reached, async: asyncChunks };
}

// Set of modules synchronously reachable from a root module (module-level DFS,
// deterministic lexicographic traversal; cycles collapse naturally).
export function reachableModules(graph, roots) {
  const out = new Set();
  const stack = [...roots];
  while (stack.length) {
    const name = stack.pop();
    if (out.has(name)) continue;
    out.add(name);
    const edges = graph.syncEdges.get(name) || [];
    for (let i = edges.length - 1; i >= 0; i--) {
      if (!out.has(edges[i])) stack.push(edges[i]);
    }
  }
  return out;
}

// Deterministic DFS post-order over the given module set.
// `roots` defines the traversal start (virtual roots are already in moduleSet).
// Children are visited in lexicographic module-path order.
export function dfsPostOrder(graph, moduleSet, roots) {
  const visited = new Set();
  const order = [];
  // Iterative DFS with an explicit post-order marker.
  const stack = [];
  for (let i = roots.length - 1; i >= 0; i--) {
    if (moduleSet.has(roots[i])) stack.push({ name: roots[i], phase: 0 });
  }
  while (stack.length) {
    const frame = stack[stack.length - 1];
    const name = frame.name;
    if (frame.phase === 0) {
      if (visited.has(name)) {
        stack.pop();
        continue;
      }
      visited.add(name);
      frame.phase = 1;
      const edges = graph.syncEdges.get(name) || [];
      for (let i = edges.length - 1; i >= 0; i--) {
        const child = edges[i];
        if (moduleSet.has(child) && !visited.has(child)) {
          stack.push({ name: child, phase: 0 });
        }
      }
    } else {
      order.push(name);
      stack.pop();
    }
  }
  // Defensive: any module not reachable from the supplied roots still gets a
  // deterministic slot (cannot happen for well-formed chunk roots).
  for (const name of moduleSet) {
    if (!visited.has(name)) order.push(name);
  }
  return order;
}
