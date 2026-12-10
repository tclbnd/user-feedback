// Enumerate every directed simple cycle in a graph, canonically rotated to
// start/end at the lexicographically smallest node. Nodes are strings;
// `sortedNodes` is the sorted list of valid nodes and `adj` maps each node
// to an array of already-filtered neighbour ids (self loops allowed).

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

export function enumerateCanonicalCycles(sortedNodes, adj) {
  const cycles = [];
  for (const start of sortedNodes) {
    const path = [start];
    const visited = new Set([start]);
    const dfs = (cur) => {
      for (const nb of adj.get(cur) || []) {
        if (nb === start) {
          cycles.push([...path, start]);
        } else if (nb > start && !visited.has(nb)) {
          visited.add(nb);
          path.push(nb);
          dfs(nb);
          path.pop();
          visited.delete(nb);
        }
      }
    };
    dfs(start);
  }
  cycles.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i += 1) {
      const c = cmpStr(a[i], b[i]);
      if (c !== 0) return c;
    }
    return a.length - b.length;
  });
  return cycles;
}
