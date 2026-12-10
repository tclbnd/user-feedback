// 按入口归属分块：公共模块独立成块以减少冗余字节，块内按确定性拓扑序排列。

import { createHash } from 'node:crypto';

export function keptGraph(graph, shaker) {
  const kept = new Set();
  const links = new Map();
  for (const path of shaker.reached) {
    const mod = graph.modules.get(path);
    if (shaker.isKept(mod)) kept.add(path);
    const out = new Set();
    for (const specifier of mod.edges) {
      const next = graph.target(mod, specifier);
      if (next && shaker.reached.has(next.path)) out.add(next.path);
    }
    links.set(path, [...out].sort());
  }
  return { kept, links };
}

export function topoOrder(entries, links) {
  const order = [];
  const state = new Map();
  const visit = (path) => {
    if (state.get(path)) return;
    state.set(path, 1);
    for (const next of links.get(path) || []) visit(next);
    order.push(path);
  };
  for (const path of [...entries].sort()) {
    if (links.has(path)) visit(path);
  }
  for (const path of [...links.keys()].sort()) visit(path);
  return order;
}

export function assignChunks(entries, links) {
  const masks = new Map();
  for (const entry of [...entries].sort()) {
    if (!links.has(entry)) continue;
    const stack = [entry];
    const seen = new Set();
    while (stack.length) {
      const path = stack.pop();
      if (seen.has(path)) continue;
      seen.add(path);
      if (!masks.has(path)) masks.set(path, new Set());
      masks.get(path).add(entry);
      for (const next of links.get(path) || []) stack.push(next);
    }
  }
  return masks;
}

export function buildChunks(entries, links, masks, order, bytesOf) {
  const groups = new Map();
  for (const path of order) {
    const owners = [...(masks.get(path) || [])].sort();
    const key = owners.join('+');
    if (!groups.has(key)) groups.set(key, { owners, modules: [] });
    groups.get(key).modules.push(path);
  }
  const chunks = [];
  for (const group of groups.values()) {
    const single = group.owners.length === 1;
    const name = single ? `entry:${group.owners[0]}` : `shared:${group.owners.join('+')}`;
    const bytes = group.modules.reduce((sum, path) => sum + bytesOf(path), 0);
    chunks.push({ name, entries: group.owners, modules: group.modules, bytes });
  }
  chunks.sort((left, right) => (left.name < right.name ? -1 : left.name > right.name ? 1 : 0));
  return chunks;
}

export function digestOf(payload) {
  const canonical = JSON.stringify(payload);
  return createHash('sha256').update(canonical).digest('hex').slice(0, 16);
}
