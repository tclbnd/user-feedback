import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function cleanHtmlBasic(text) {
  return String(text).replace(/<script[\s\S]*?<\/script>/gi, '');
}

function cleanCssBasic(text) {
  return String(text)
    .split(';')
    .map(item => item.trim())
    .filter(item => item && !/^behavior:/i.test(item))
    .join('; ');
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) return value.map(item => cleanNode(item, removed));
  if (!value || typeof value !== 'object') return value;
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === 'robotTelemetryUrl' || key === 'workOrderGuideUrl' || key === 'cabinMapUrl') {
      if (typeof item === 'string' && (item.startsWith('https://') || item.startsWith('/'))) out[key] = item;
      else removed.endpoints++;
    } else if (key === 'cabinTypes' && Array.isArray(item)) {
      const kept = [];
      for (const entry of item) {
        const cabin = typeof entry === 'string' ? entry.trim().toUpperCase() : '';
        if (cabin.length >= 9 && !kept.includes(cabin)) kept.push(cabin);
        else if (cabin.length < 9) removed.cabins++;
      }
      out[key] = kept;
    } else if (key === 'admissionMode' && typeof item === 'string') {
      out[key] = item.trim().toLowerCase();
    } else if ((key === 'workNoticeHtml' || key === 'gasAlertHtml') && typeof item === 'string') {
      out[key] = cleanHtmlBasic(item);
    } else if (key === 'patrolPanelCss' && typeof item === 'string') {
      out[key] = cleanCssBasic(item);
    } else {
      out[key] = cleanNode(item, removed);
    }
  }
  return out;
}

export function cleanPatrolPolicies(configObj) {
  const removed = { endpoints: 0, cabins: 0, modes: 0, headers: 0, keys: 0 };
  const config = cleanNode(configObj, removed);
  return { ok: true, config, removed, duplicate_compartments: [], relay_cycles: [] };
}

export function auditGalleryDist(directory) {
  const root = resolve(directory);
  const manifestName = 'gallery-ops-manifest.json';
  const manifest = JSON.parse(readFileSync(join(root, manifestName), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set([manifestName]);
  for (const [id, spec] of Object.entries(manifest.chunks || {})) {
    if (!spec?.file) continue;
    if (!files.has(spec.file)) {
      broken_refs.push({ chunk: id, path: spec.file });
      continue;
    }
    referenced.add(spec.file);
    const body = readFileSync(join(root, spec.file));
    if (!spec.integrity) {
      sri_issues.push({ chunk: id, path: spec.file, reason: 'missing' });
    } else {
      const [alg, b64] = String(spec.integrity).split('-');
      if (alg === 'sha256' && createHash('sha256').update(body).digest('base64') !== b64) {
        sri_issues.push({ chunk: id, path: spec.file, reason: 'mismatch' });
      }
    }
  }
  const orphan_assets = Array.from(files).filter(name => !referenced.has(name)).sort();
  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles: [],
    credential_locations: [],
  };
}

export function benchmark(configPath, directory) {
  const start = process.hrtime.bigint();
  const src = JSON.parse(readFileSync(configPath, 'utf8'));
  const cleaned = cleanPatrolPolicies(src);
  const audited = auditGalleryDist(directory);
  return {
    ok: true,
    policies: Array.isArray(cleaned.config?.policies) ? cleaned.config.policies.length : 0,
    removed: cleaned.removed,
    duplicate_compartments: cleaned.duplicate_compartments.length,
    relay_cycles: cleaned.relay_cycles.length,
    orphan_assets: audited.orphan_assets.length,
    broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length,
    module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - start) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, first, second]) {
  if (cmd === 'clean') return cleanPatrolPolicies(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditGalleryDist(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node tunnelguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
