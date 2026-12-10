// 按入口归属分块：公共模块独立成块，块内使用确定性拓扑序。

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

// Iterative deterministic post-order DFS.  Neighbor lists are already sorted.
// A back edge into an active frame is a cycle edge; the first-discovered
// frame remains the cycle anchor and the finite post-order still converges.
export function topoOrder(entries, links) {
  const order = [];
  const state = new Map(); // 0 = unvisited, 1 = active, 2 = finished

  const visitRoot = (root) => {
    if (state.get(root) === 2) return;
    const stack = [{ path: root, next: 0 }];
    state.set(root, 1);
    while (stack.length) {
      const frame = stack[stack.length - 1];
      const neighbors = links.get(frame.path) || [];
      if (frame.next < neighbors.length) {
        const path = neighbors[frame.next];
        frame.next += 1;
        const status = state.get(path);
        if (status === 2 || status === 1) continue;
        state.set(path, 1);
        stack.push({ path, next: 0 });
      } else {
        state.set(frame.path, 2);
        order.push(frame.path);
        stack.pop();
      }
    }
  };

  for (const path of [...entries].sort()) {
    if (links.has(path)) visitRoot(path);
  }
  for (const path of [...links.keys()].sort()) {
    if (!state.has(path)) visitRoot(path);
  }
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
      const neighbors = links.get(path) || [];
      // Push in reverse so the sorted traversal is stable for debugging.
      for (let i = neighbors.length - 1; i >= 0; i -= 1) {
        stack.push(neighbors[i]);
      }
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
    const name = single
      ? `entry:${group.owners[0]}`
      : `shared:${group.owners.join('+')}`;
    const bytes = group.modules.reduce((sum, path) => sum + bytesOf(path), 0);
    chunks.push({ name, entries: group.owners, modules: group.modules, bytes });
  }
  chunks.sort((left, right) => (left.name < right.name ? -1 : left.name > right.name ? 1 : 0));
  return chunks;
}

export { digestOf } from './digest.mjs';
