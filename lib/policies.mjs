import { isSafePublicHttps, isSafeUrlLike } from './address.mjs';
import { cleanHtml } from './html.mjs';
import { cleanCss } from './css.mjs';

const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const MODES = new Set(['UV_FILTER', 'ELECTRO_CHLOR', 'EXCHANGE_D1', 'RECEPTION', 'EXEMPT']);
const IMO = new Set(['d1-exchange', 'd2-discharge', 'emergency-hold']);
const URL_FIELDS = new Set(['pscReportUrl', 'ballastLogUrl', 'portRuleUrl']);
const HEADER_FIELDS = new Set(['maritimeHeaders']);

function isReservedKey(k) {
  return PROTO_KEYS.has(k);
}

function deepClean(v, ctx) {
  if (Array.isArray(v)) {
    const out = [];
    for (const x of v) out.push(deepClean(x, ctx));
    return out;
  }
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const k of Object.keys(v)) {
    if (isReservedKey(k)) {
      ctx.removed.keys += 1;
      continue;
    }
    const val = v[k];
    if (URL_FIELDS.has(k)) {
      const ok = k === 'pscReportUrl'
        ? (typeof val === 'string' && isSafePublicHttps(val))
        : (typeof val === 'string' && isSafeUrlLike(val));
      if (ok) out[k] = val;
      else ctx.removed.addresses += 1;
      continue;
    }
    if (HEADER_FIELDS.has(k)) {
      out[k] = cleanHeaders(val, ctx);
      continue;
    }
    if (k === 'treatmentModes' && Array.isArray(val)) {
      out[k] = cleanModes(val, ctx);
      continue;
    }
    if ((k === 'pscHintHtml' || k === 'crewNoticeHtml') && typeof val === 'string') {
      const cleaned = cleanHtml(val);
      if (cleaned !== undefined) out[k] = cleaned;
      continue;
    }
    if (k === 'bridgeSheetCss' && typeof val === 'string') {
      out[k] = cleanCss(val);
      continue;
    }
    if (k === 'imoStandard') {
      if (typeof val !== 'string') {
        ctx.removed.policies += 1;
        continue;
      }
      const s = val.trim().toLowerCase();
      if (IMO.has(s)) out[k] = s;
      else ctx.removed.policies += 1;
      continue;
    }
    out[k] = deepClean(val, ctx);
  }
  return out;
}

function cleanModes(val, ctx) {
  const seen = new Set();
  const kept = [];
  for (const m of val) {
    const s = typeof m === 'string' ? m.trim().toUpperCase() : '';
    if (typeof m === 'string' && MODES.has(s)) {
      if (!seen.has(s)) {
        seen.add(s);
        kept.push(s);
      }
    } else {
      ctx.removed.modes += 1;
    }
  }
  return kept;
}

function cleanHeaders(val, ctx) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return val;
  const out = {};
  for (const k of Object.keys(val)) {
    if (isReservedKey(k)) {
      ctx.removed.keys += 1;
      continue;
    }
    const v = val[k];
    if (typeof v !== 'string' || /[\r\n\u0000]/.test(k) || /[\r\n\u0000]/.test(v)) {
      ctx.removed.headers += 1;
      continue;
    }
    out[k] = v;
  }
  const lowerCounts = new Map();
  for (const k of Object.keys(out)) {
    const lk = k.toLowerCase();
    lowerCounts.set(lk, (lowerCounts.get(lk) || 0) + 1);
  }
  for (const k of Object.keys(out)) {
    if ((lowerCounts.get(k.toLowerCase()) || 0) > 1) {
      delete out[k];
      ctx.removed.headers += 1;
    }
  }
  return out;
}

export function normalizeImo(s) {
  if (typeof s !== 'string') return '';
  return s.trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function enumerateCycles(nodes, getAdj) {
  // Johnson-style DFS enumeration using a Set-based visited index.
  const index = new Map();
  nodes.forEach((n, i) => index.set(n, i));
  const cycles = [];
  const seenKeys = new Set();
  const n = nodes.length;
  for (let s = 0; s < n; s++) {
    const start = nodes[s];
    const path = [start];
    const onPath = new Set([start]);
    const order = new Map();
    const stack = [[s, 0]];
    while (stack.length) {
      const top = stack[stack.length - 1];
      const [nodeIdx, pos] = top;
      const node = nodes[nodeIdx];
      const adj = getAdj(node);
      if (pos >= adj.length) {
        stack.pop();
        const removed = path.pop();
        onPath.delete(removed);
        continue;
      }
      top[1] = pos + 1;
      const nxt = adj[pos];
      const ni = index.get(nxt);
      if (ni === undefined || ni < s) continue;
      if (nxt === start) {
        if (path.length >= 2) {
          const len = path.length;
          let best = 0;
          for (let j = 1; j < len; j++) if (path[j] < path[best]) best = j;
          const rot = [];
          for (let j = 0; j < len; j++) rot.push(path[(best + j) % len]);
          const key = rot.join('\u0001');
          if (!seenKeys.has(key)) {
            seenKeys.add(key);
            rot.push(rot[0]);
            cycles.push(rot);
          }
        }
        continue;
      }
      if (onPath.has(nxt)) continue;
      onPath.add(nxt);
      path.push(nxt);
      stack.push([ni, 0]);
    }
  }
  return cycles;
}

function findCycles(portMap) {
  const nodes = Array.from(portMap.keys()).sort();
  const adjCache = new Map();
  const getAdj = (n) => {
    if (!adjCache.has(n)) adjCache.set(n, (portMap.get(n) || []).slice().sort());
    return adjCache.get(n);
  };
  return enumerateCycles(nodes, getAdj);
}

export function analyzeFleets(policies) {
  const fleetVessels = new Map();
  const fleetPorts = new Map();
  if (!Array.isArray(policies)) return { duplicate_vessels: [], voyage_cycles: [] };
  for (const p of policies) {
    if (!p || typeof p !== 'object') continue;
    const fc = typeof p.fleetCode === 'string' ? p.fleetCode : null;
    if (fc === null) continue;
    if (Array.isArray(p.vessels)) {
      if (!fleetVessels.has(fc)) fleetVessels.set(fc, new Map());
      const vm = fleetVessels.get(fc);
      const local = new Set();
      for (const v of p.vessels) {
        if (!v || typeof v !== 'object') continue;
        const imo = normalizeImo(v.imoNumber);
        if (!imo || local.has(imo)) continue;
        local.add(imo);
        if (!vm.has(imo)) vm.set(imo, []);
        vm.get(imo).push(p.id);
      }
    }
    if (Array.isArray(p.nextPorts)) {
      if (!fleetPorts.has(fc)) fleetPorts.set(fc, new Map());
      const pm = fleetPorts.get(fc);
      for (const e of p.nextPorts) {
        if (!e || typeof e !== 'object') continue;
        const from = e.from;
        const to = e.to;
        if (typeof from === 'string' && from) {
          if (!pm.has(from)) pm.set(from, new Set());
          if (typeof to === 'string' && to) pm.get(from).add(to);
          else if (Array.isArray(to)) for (const t of to) if (typeof t === 'string' && t) pm.get(from).add(t);
        }
      }
    }
  }
  const duplicate_vessels = [];
  for (const [fleetCode, vm] of fleetVessels) {
    for (const [imoNumber, ids] of vm) {
      if (ids.length < 2) continue;
      duplicate_vessels.push({ fleetCode, imoNumber, policies: ids.slice().sort() });
    }
  }
  duplicate_vessels.sort((a, b) => {
    if (a.fleetCode !== b.fleetCode) return a.fleetCode < b.fleetCode ? -1 : 1;
    if (a.imoNumber !== b.imoNumber) return a.imoNumber < b.imoNumber ? -1 : 1;
    return 0;
  });
  const voyage_cycles = [];
  for (const [fleetCode, pm] of fleetPorts) {
    const cycles = findCycles(new Map(Array.from(pm, ([k, v]) => [k, Array.from(v)])));
    for (const c of cycles) voyage_cycles.push({ fleetCode, cycle: c });
  }
  voyage_cycles.sort((a, b) => {
    if (a.fleetCode !== b.fleetCode) return a.fleetCode < b.fleetCode ? -1 : 1;
    const ca = a.cycle;
    const cb = b.cycle;
    for (let i = 0; i < Math.min(ca.length, cb.length); i++) {
      if (ca[i] !== cb[i]) return ca[i] < cb[i] ? -1 : 1;
    }
    return ca.length - cb.length;
  });
  return { duplicate_vessels, voyage_cycles };
}

export function cleanBallastPolicies(val) {
  const removed = { addresses: 0, modes: 0, headers: 0, keys: 0, policies: 0 };
  const ctx = { removed };
  const config = deepClean(val, ctx);
  const { duplicate_vessels, voyage_cycles } = analyzeFleets(
    config && typeof config === 'object' ? config.policies : null);
  return { ok: true, config, removed, duplicate_vessels, voyage_cycles };
}
