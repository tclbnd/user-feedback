import { isValidEndpoint } from './url-guard.mjs';
import { sanitizeHtml } from './html-sanitize.mjs';
import { sanitizeCss } from './css-sanitize.mjs';
import { duplicateBulletins, cascadeCycles } from './graph.mjs';

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const SIGNAL_COLORS = new Set(['BLUE', 'YELLOW', 'ORANGE', 'RED', 'ADVISORY']);
const HAZARD_KINDS = new Set(['typhoon', 'rainstorm', 'blizzard']);
const HEADER_CONTROL_RE = /[\r\n\0]/;
const ENDPOINT_FIELDS = [
  ['capFeedWebhookUrl', false],
  ['radarOverlayUrl', true],
  ['shelterMapUrl', true],
];

const isObject = v => v !== null && typeof v === 'object' && !Array.isArray(v);

function stripReservedKeys(value, removed) {
  if (Array.isArray(value)) {
    for (const item of value) stripReservedKeys(item, removed);
    return;
  }
  if (!isObject(value)) return;
  for (const key of Object.keys(value)) {
    if (RESERVED_KEYS.has(key)) {
      removed.keys++;
      delete value[key];
    }
  }
  for (const key of Object.keys(value)) stripReservedKeys(value[key], removed);
}

function cleanSignalColors(policy, removed) {
  if (!Object.prototype.hasOwnProperty.call(policy, 'signalColors')) return;
  const colors = policy.signalColors;
  if (!Array.isArray(colors)) {
    removed.signals++;
    delete policy.signalColors;
    return;
  }
  const kept = [];
  const seen = new Set();
  for (const item of colors) {
    if (typeof item !== 'string') { removed.signals++; continue; }
    const normalized = item.trim().toUpperCase();
    if (!SIGNAL_COLORS.has(normalized)) { removed.signals++; continue; }
    if (!seen.has(normalized)) {
      seen.add(normalized);
      kept.push(normalized);
    }
  }
  policy.signalColors = kept;
}

function cleanHazardKind(policy, removed) {
  if (!Object.prototype.hasOwnProperty.call(policy, 'hazardKind')) return;
  const value = policy.hazardKind;
  if (typeof value !== 'string') {
    removed.policies++;
    delete policy.hazardKind;
    return;
  }
  const normalized = value.trim().toLowerCase();
  if (!HAZARD_KINDS.has(normalized)) {
    removed.policies++;
    delete policy.hazardKind;
  } else {
    policy.hazardKind = normalized;
  }
}

function headerEntryParts(entry) {
  if (Array.isArray(entry)) return { name: entry.length ? String(entry[0] ?? '') : '', value: entry[1] };
  if (isObject(entry)) {
    const name = entry.name ?? entry.key ?? entry.header ?? entry.headerName ?? '';
    const value = entry.value ?? entry.val ?? entry.headerValue;
    return { name: String(name ?? ''), value };
  }
  return { name: '', value: undefined };
}

function cleanHeaderContainer(container, key, removed) {
  const headers = container[key];
  if (isObject(headers)) {
    const entries = Object.entries(headers);
    const frequency = new Map();
    for (const [name] of entries) {
      const lower = name.toLowerCase();
      frequency.set(lower, (frequency.get(lower) || 0) + 1);
    }
    for (const [name, value] of entries) {
      let invalid = (frequency.get(name.toLowerCase()) || 0) > 1;
      if (HEADER_CONTROL_RE.test(name)) invalid = true;
      if (typeof value !== 'string') invalid = true;
      else if (HEADER_CONTROL_RE.test(value)) invalid = true;
      if (invalid) {
        removed.headers++;
        delete headers[name];
      }
    }
    return;
  }
  if (Array.isArray(headers)) {
    const parts = headers.map(headerEntryParts);
    const frequency = new Map();
    for (const part of parts) {
      const lower = part.name.toLowerCase();
      frequency.set(lower, (frequency.get(lower) || 0) + 1);
    }
    const kept = [];
    headers.forEach((entry, index) => {
      const { name, value } = parts[index];
      let invalid = (frequency.get(name.toLowerCase()) || 0) > 1;
      if (HEADER_CONTROL_RE.test(name)) invalid = true;
      if (typeof value !== 'string') invalid = true;
      else if (HEADER_CONTROL_RE.test(value)) invalid = true;
      if (invalid) removed.headers++;
      else kept.push(entry);
    });
    container[key] = kept;
  }
}

function cleanPolicy(policy, removed) {
  for (const [field, allowRelative] of ENDPOINT_FIELDS) {
    if (!Object.prototype.hasOwnProperty.call(policy, field)) continue;
    if (!isValidEndpoint(policy[field], allowRelative)) {
      removed.endpoints++;
      delete policy[field];
    }
  }
  cleanSignalColors(policy, removed);
  cleanHazardKind(policy, removed);
  if (typeof policy.defenseGuideHtml === 'string') policy.defenseGuideHtml = sanitizeHtml(policy.defenseGuideHtml);
  if (typeof policy.bulletinNoteHtml === 'string') policy.bulletinNoteHtml = sanitizeHtml(policy.bulletinNoteHtml);
  if (typeof policy.alertRibbonCss === 'string') policy.alertRibbonCss = sanitizeCss(policy.alertRibbonCss);
  if (Object.prototype.hasOwnProperty.call(policy, 'broadcastHeaders')) cleanHeaderContainer(policy, 'broadcastHeaders', removed);
}

export function cleanConfig(config) {
  const removed = { endpoints: 0, signals: 0, headers: 0, keys: 0, policies: 0 };
  if (!isObject(config)) throw new Error('发布策略配置必须是 JSON 对象');
  stripReservedKeys(config, removed);
  const policies = Array.isArray(config.alertPolicies) ? config.alertPolicies : [];
  for (const policy of policies) if (isObject(policy)) cleanPolicy(policy, removed);
  if (Object.prototype.hasOwnProperty.call(config, 'broadcastHeaders')) cleanHeaderContainer(config, 'broadcastHeaders', removed);
  return {
    weather_config: config,
    removed,
    duplicate_bulletins: duplicateBulletins(policies),
    cascade_cycles: cascadeCycles(policies),
  };
}
