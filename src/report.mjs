// 把图分析结果汇总为 README 规定的 JSON 报告。

import { Graph } from './graph.mjs';
import { Shaker } from './shake.mjs';
import {
  assignChunks,
  buildChunks,
  keptGraph,
  topoOrder,
} from './chunks.mjs';
import { digestOf } from './digest.mjs';

export function normalizeEntryPath(entry) {
  let path = String(entry);
  if (path.startsWith('./')) path = path.slice(2);
  const parts = [];
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') parts.pop();
    else parts.push(part);
  }
  return parts.join('/');
}

export function analyzeReport({ files, manifest, entries }) {
  const known = new Set(files.keys());
  const roots = [];
  for (const entry of entries) {
    const path = normalizeEntryPath(entry);
    if (!known.has(path)) throw new Error(`entry not found: ${entry}`);
    roots.push(path);
  }
  if (roots.length === 0) throw new Error('at least one entry is required');

  const graph = new Graph(files, manifest);
  const shaker = new Shaker(graph, roots);
  shaker.run();

  const { kept, links } = keptGraph(graph, shaker);
  const masks = assignChunks(roots, links);
  const ordered = topoOrder(roots, links)
    .filter((path) => masks.has(path) && kept.has(path));
  const reachable = new Set(ordered);
  const bytesOf = (path) => shaker.keptBytes(graph.modules.get(path));
  const chunks = buildChunks(roots, links, masks, ordered, bytesOf);

  const retained = [];
  const eliminated = [];
  let retainedCount = 0;
  let eliminatedCount = 0;

  for (const path of [...shaker.reached].sort()) {
    const mod = graph.modules.get(path);
    const aliveNames = [];
    const goneNames = [];
    for (const name of [...mod.locals.keys()].sort()) {
      if (reachable.has(path) && shaker.isLive(path, name)) aliveNames.push(name);
      else goneNames.push(name);
    }
    if (aliveNames.length) {
      retained.push({ module: path, names: aliveNames });
      retainedCount += aliveNames.length;
    }
    if (goneNames.length) {
      eliminated.push({ module: path, names: goneNames });
      eliminatedCount += goneNames.length;
    }
  }

  const sideEffectOrder = ordered.filter((path) => shaker.sideEffectPaths.has(path));
  const droppedModules = [...shaker.reached]
    .filter((path) => !reachable.has(path))
    .sort();
  const conflicts = [...graph.conflicts.values()].sort((left, right) => {
    if (left.module !== right.module) return left.module < right.module ? -1 : 1;
    return left.name < right.name ? -1 : left.name > right.name ? 1 : 0;
  });

  const sourceBytes = [...shaker.reached]
    .reduce((sum, path) => sum + Buffer.byteLength(files.get(path), 'utf8'), 0);
  const totalBytes = chunks.reduce((sum, chunk) => sum + chunk.bytes, 0);
  const symbolTotal = retainedCount + eliminatedCount;

  const report = {
    ok: true,
    entries: roots,
    module_count: shaker.reached.size,
    kept_count: reachable.size,
    retained_symbols: retained,
    retained_count: retainedCount,
    eliminated_symbols: eliminated,
    eliminated_count: eliminatedCount,
    conflicts,
    externals: [...graph.externals].sort(),
    side_effect_order: sideEffectOrder,
    dropped_modules: droppedModules,
    chunks,
    source_bytes: sourceBytes,
    total_bytes: totalBytes,
    shake_ratio: symbolTotal
      ? Math.round((eliminatedCount / symbolTotal) * 1e6) / 1e6
      : 0,
  };

  report.digest = digestOf({
    retained_symbols: retained,
    eliminated_symbols: eliminated,
    conflicts,
    side_effect_order: sideEffectOrder,
    dropped_modules: droppedModules,
    chunks,
  });

  return report;
}
