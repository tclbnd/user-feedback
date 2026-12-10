// 对外入口：读取工程、运行裁剪分析、汇总保留清单与冲突表、按入口分块并给出结果校验值。

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

import { Graph } from './graph.mjs';
import { Shaker } from './shake.mjs';
import { assignChunks, buildChunks, digestOf, keptGraph, topoOrder } from './chunks.mjs';

export function collectSources(root) {
  const files = new Map();
  const walk = (relative) => {
    const here = relative ? join(root, relative) : root;
    for (const name of readdirSync(here).sort()) {
      if (name.startsWith('.') || name === 'node_modules') continue;
      const next = relative ? `${relative}/${name}` : name;
      if (statSync(join(root, next)).isDirectory()) walk(next);
      else if (next.endsWith('.mjs')) files.set(next, readFileSync(join(root, next), 'utf8'));
    }
  };
  walk('');
  return files;
}

export function readManifest(root) {
  try {
    return JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
  } catch {
    return {};
  }
}

export function analyze({ files, manifest, entries }) {
  const known = new Set(files.keys());
  const roots = [];
  for (const entry of entries) {
    const path = entry.startsWith('./') ? entry.slice(2) : entry;
    if (!known.has(path)) throw new Error(`entry not found: ${entry}`);
    roots.push(path);
  }
  if (roots.length === 0) throw new Error('at least one entry is required');
  const graph = new Graph(files, manifest);
  const shaker = new Shaker(graph, roots);
  shaker.run();

  const { kept, links } = keptGraph(graph, shaker);
  const masks = assignChunks(roots, links);
  const order = topoOrder(roots, links)
    .filter((path) => masks.has(path) && kept.has(path));
  const reachable = new Set(order);
  const bytesOf = (path) => shaker.keptBytes(graph.modules.get(path));
  const chunks = buildChunks(roots, links, masks, order, bytesOf);

  const retained = [];
  const eliminated = [];
  let retainedCount = 0;
  let eliminatedCount = 0;
  for (const path of [...shaker.reached].sort()) {
    const mod = graph.modules.get(path);
    const alive = [];
    const gone = [];
    for (const name of [...mod.locals.keys()].sort()) {
      if (reachable.has(path) && shaker.isLive(path, name)) alive.push(name);
      else gone.push(name);
    }
    if (alive.length) {
      retained.push({ module: path, names: alive });
      retainedCount += alive.length;
    }
    if (gone.length) {
      eliminated.push({ module: path, names: gone });
      eliminatedCount += gone.length;
    }
  }

  const effectOrder = order.filter((path) => shaker.keptEffects.get(path));
  const dropped = [...shaker.reached].filter((path) => !reachable.has(path)).sort();
  const conflicts = [...graph.conflicts.values()].sort((left, right) => {
    if (left.module !== right.module) return left.module < right.module ? -1 : 1;
    return left.name < right.name ? -1 : left.name > right.name ? 1 : 0;
  });
  const sourceBytes = [...shaker.reached]
    .reduce((sum, path) => sum + Buffer.byteLength(files.get(path), 'utf8'), 0);
  const totalBytes = chunks.reduce((sum, chunk) => sum + chunk.bytes, 0);
  const span = retainedCount + eliminatedCount;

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
    side_effect_order: effectOrder,
    dropped_modules: dropped,
    chunks,
    source_bytes: sourceBytes,
    total_bytes: totalBytes,
    shake_ratio: span ? Math.round((eliminatedCount / span) * 1e6) / 1e6 : 0,
  };
  report.digest = digestOf({
    retained_symbols: retained,
    eliminated_symbols: eliminated,
    conflicts,
    side_effect_order: effectOrder,
    dropped_modules: dropped,
    chunks,
  });

  return report;
}

export function analyzeDirectory(root, entries) {
  return analyze({
    files: collectSources(root),
    manifest: readManifest(root),
    entries,
  });
}
