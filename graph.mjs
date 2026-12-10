import { cmpArray, cmpText } from './url-guard.mjs';

export function buildGraph(pairs) {
  const graph = new Map();
  const ensure = node => {
    const key = String(node);
    if (!graph.has(key)) graph.set(key, new Set());
    return graph.get(key);
  };
  for (const [from, to] of pairs) {
    if (from === null || from === undefined || to === null || to === undefined) continue;
    const a = String(from), b = String(to);
    if (!a || !b) continue;
    ensure(a).add(b);
    ensure(b);
  }
  return graph;
}

export function enumerateSimpleCycles(graph) {
  const nodes = [...graph.keys()].sort(cmpText);
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const seen = new Set([start]);
    const dfs = current => {
      const nexts = [...(graph.get(current) || [])].sort(cmpText);
      for (const next of nexts) {
        if (next === start) {
          cycles.push([...path, start]);
          continue;
        }
        if (seen.has(next) || cmpText(next, start) < 0) continue;
        seen.add(next);
        path.push(next);
        dfs(next);
        path.pop();
        seen.delete(next);
      }
    };
    dfs(start);
  }
  return cycles.sort(cmpArray);
}

export function normalizeBulletinId(value) {
  return String(value ?? '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

export function duplicateBulletins(policies) {
  const byBureau = new Map();
  for (const policy of policies) {
    if (!policy || typeof policy !== 'object') continue;
    const bureau = policy.bureauCode;
    if (typeof bureau !== 'string' || !bureau || typeof policy.bulletinId !== 'string') continue;
    const id = normalizeBulletinId(policy.bulletinId);
    if (!id) continue;
    if (!byBureau.has(bureau)) byBureau.set(bureau, new Map());
    const ids = byBureau.get(bureau);
    ids.set(id, (ids.get(id) || 0) + 1);
  }
  return [...byBureau.entries()]
    .map(([bureauCode, ids]) => ({
      bureauCode,
      bulletinIds: [...ids.keys()].filter(id => ids.get(id) > 1).sort(cmpText),
    }))
    .filter(item => item.bulletinIds.length > 0)
    .sort((a, b) => cmpText(a.bureauCode, b.bureauCode));
}

export function cascadeCycles(policies) {
  const pairs = [];
  for (const policy of policies) {
    if (!policy || typeof policy !== 'object') continue;
    const from = policy.bureauCode;
    if (typeof from !== 'string' || !from || !Array.isArray(policy.forwardBureaus)) continue;
    for (const to of policy.forwardBureaus) pairs.push([from, to]);
  }
  return enumerateSimpleCycles(buildGraph(pairs));
}
