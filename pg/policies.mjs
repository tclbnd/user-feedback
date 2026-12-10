// Policy purification + reserve-zone topology checks.

import { validateEndpoint } from './urlcheck.mjs';
import { cleanPatrolHtml } from './sanitize-html.mjs';
import { cleanMarkerCss } from './sanitize-css.mjs';

const SPECIES_TIERS = new Set([
  'FLAGSHIP_ENDANGERED',
  'NATIONAL_CLASS_I',
  'NATIONAL_CLASS_II',
  'KEYSTONE_PREDATOR',
  'MIGRATORY_CORRIDOR',
]);
const PATROL_TIERS = new Set(['routine-watch', 'ranger-dispatch', 'emergency-cordon']);
const DANGER_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ENDPOINT_KEYS = new Set(['cameraAlertUrl', 'patrolNoticeUrl', 'habitatMapUrl']);
const HEADER_TOKEN = /^[A-Za-z0-9!#$%&'*+.^_`|~-]+$/;

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function cleanReserveHeaders(value, removed) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    removed.headers += 1;
    return null;
  }
  const entries = [];
  for (const key of Object.keys(value)) {
    if (DANGER_KEYS.has(key)) {
      removed.keys += 1; // deep prototype-pollution reserved keys
      continue;
    }
    entries.push([key, value[key]]);
  }
  const groups = new Map();
  for (const [key, val] of entries) {
    const lower = key.toLowerCase();
    let group = groups.get(lower);
    if (!group) { group = []; groups.set(lower, group); }
    group.push([key, val]);
  }
  const out = {};
  for (const group of groups.values()) {
    if (group.length > 1) {
      // Case conflicts: every variant of the same lowercase name is removed.
      removed.headers += group.length;
      continue;
    }
    const [key, val] = group[0];
    if (!HEADER_TOKEN.test(key)) { removed.headers += 1; continue; }
    if (typeof val !== 'string') { removed.headers += 1; continue; }
    if (val.includes('\r') || val.includes('\n') || val.includes('\0')) {
      removed.headers += 1;
      continue;
    }
    out[key] = val;
  }
  return out;
}

function cleanObject(obj, removed) {
  const out = {};
  for (const key of Object.keys(obj)) {
    if (DANGER_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    const val = obj[key];
    if (ENDPOINT_KEYS.has(key)) {
      const relativeAllowed = key !== 'cameraAlertUrl';
      if (typeof val === 'string' && validateEndpoint(val, { relativeAllowed })) {
        out[key] = val; // keep original value/casing of accepted endpoints
      } else {
        removed.endpoints += 1;
      }
    } else if (key === 'speciesTiers') {
      if (!Array.isArray(val)) {
        removed.tiers += 1;
        continue;
      }
      const kept = [];
      const seen = new Set();
      for (const entry of val) {
        if (typeof entry !== 'string') { removed.tiers += 1; continue; }
        const tier = entry.trim().toUpperCase();
        if (!SPECIES_TIERS.has(tier)) { removed.tiers += 1; continue; }
        if (!seen.has(tier)) { seen.add(tier); kept.push(tier); }
      }
      out[key] = kept;
    } else if (key === 'patrolTier') {
      if (typeof val !== 'string') { removed.responses += 1; continue; }
      const tier = val.trim().toLowerCase();
      if (!PATROL_TIERS.has(tier)) { removed.responses += 1; continue; }
      out[key] = tier;
    } else if (key === 'reserveHeaders') {
      const cleaned = cleanReserveHeaders(val, removed);
      if (cleaned !== null) out[key] = cleaned;
    } else if (key === 'patrolBulletinHtml' || key === 'habitatWarningHtml') {
      if (typeof val === 'string') out[key] = cleanPatrolHtml(val);
      // non-string: field deleted, no counter category
    } else if (key === 'markerSignCss') {
      if (typeof val === 'string') out[key] = cleanMarkerCss(val);
    } else {
      out[key] = cleanNode(val, removed);
    }
  }
  return out;
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) return value.map((item) => cleanNode(item, removed));
  if (value !== null && typeof value === 'object') return cleanObject(value, removed);
  return value;
}

export function normalizeCameraCode(code) {
  return String(code)
    .trim()
    .replace(/\s+/gu, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

function compareTuple(a, b) {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    const c = cmpStr(a[i], b[i]);
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

function analyzeTopology(policies) {
  // Group included policies by non-empty string zoneCode.
  const zones = new Map();
  for (const p of policies) {
    if (p === null || typeof p !== 'object') continue;
    if (typeof p.id !== 'string' || p.id.length === 0) continue;
    if (typeof p.zoneCode !== 'string' || p.zoneCode.length === 0) continue;
    let list = zones.get(p.zoneCode);
    if (!list) { list = []; zones.set(p.zoneCode, list); }
    const cameraCodes = new Set();
    if (Array.isArray(p.cameras)) {
      for (const cam of p.cameras) {
        const code = cam && typeof cam === 'object' ? cam.cameraCode : undefined;
        if (typeof code !== 'string') continue;
        const norm = normalizeCameraCode(code);
        if (norm) cameraCodes.add(norm); // duplicate code inside one policy counts once
      }
    }
    const routes = Array.isArray(p.relayRoutes)
      ? p.relayRoutes.filter((r) => typeof r === 'string')
      : [];
    list.push({ id: p.id, cameraCodes, routes });
  }

  // duplicate_cameras
  const duplicate_cameras = [];
  for (const [zoneCode, list] of zones) {
    const holders = new Map();
    for (const p of list) {
      for (const code of p.cameraCodes) {
        let ids = holders.get(code);
        if (!ids) { ids = new Set(); holders.set(code, ids); }
        ids.add(p.id);
      }
    }
    for (const [cameraCode, ids] of holders) {
      if (ids.size >= 2) {
        duplicate_cameras.push({ zoneCode, cameraCode, policies: Array.from(ids).sort(cmpStr) });
      }
    }
  }
  duplicate_cameras.sort((a, b) => cmpStr(a.zoneCode, b.zoneCode) || cmpStr(a.cameraCode, b.cameraCode));

  // patrol_cycles: all simple directed cycles, canonically rotated to the
  // lexicographically smallest node (which is also the enumeration start).
  const patrol_cycles = [];
  for (const [zoneCode, list] of zones) {
    const ids = list.map((p) => p.id).sort(cmpStr);
    const idSet = new Set(ids);
    const adj = new Map();
    for (const p of list) {
      const neighbors = new Set();
      for (const r of p.routes) {
        if (idSet.has(r)) neighbors.add(r); // edges only to same-zone defined policies
      }
      adj.set(p.id, Array.from(neighbors).sort(cmpStr));
    }
    for (const start of ids) {
      const path = [start];
      const visited = new Set([start]);
      const dfs = (cur) => {
        for (const nb of adj.get(cur) || []) {
          if (nb === start) {
            patrol_cycles.push({ zoneCode, cycle: [...path, start] });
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
  }
  patrol_cycles.sort((a, b) => compareTuple([a.zoneCode, ...a.cycle], [b.zoneCode, ...b.cycle]));

  return { duplicate_cameras, patrol_cycles };
}

export function cleanReservePolicies(configObj) {
  const removed = { endpoints: 0, tiers: 0, responses: 0, headers: 0, keys: 0 };
  const cleaned = cleanNode(configObj, removed);
  const config = cleaned !== null && typeof cleaned === 'object' && !Array.isArray(cleaned) ? cleaned : {};
  const policies = Array.isArray(config.policies) ? config.policies : [];
  const { duplicate_cameras, patrol_cycles } = analyzeTopology(policies);
  return { ok: true, config, removed, duplicate_cameras, patrol_cycles };
}
