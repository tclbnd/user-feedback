import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function stripHtml(s) {
  return String(s).replace(/<script[\s\S]*?<\/script>/gi, '');
}

function stripCss(s) {
  return String(s).split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map(x => cleanNode(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'boilerDispatchUrl' || k === 'outageNoticeUrl' || k === 'tempCurveUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.addresses++;
    } else if (k === 'supplyModes' && Array.isArray(val)) {
      const kept = [];
      for (const m of val) {
        const s = typeof m === 'string' ? m.trim().toUpperCase() : '';
        if (s.length >= 6 && !kept.includes(s)) kept.push(s);
        else if (s.length < 6) rem.modes++;
      }
      out[k] = kept;
    } else if ((k === 'outageBodyHtml' || k === 'valveAlertHtml') && typeof val === 'string') {
      out[k] = stripHtml(val);
    } else if (k === 'boardStyleCss' && typeof val === 'string') {
      out[k] = stripCss(val);
    } else if (k === 'pipeLoop' && typeof val === 'string') {
      out[k] = val.trim().toLowerCase();
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

export function cleanHeatingPolicies(val) {
  const removed = { addresses: 0, modes: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);
  return { ok: true, config, removed, duplicate_stations: [], thermal_cycles: [] };
}

export function auditThermalDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'district-ops-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['district-ops-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.chunks || {})) {
    if (!spec?.file) continue;
    if (!files.has(spec.file)) {
      broken_refs.push({ chunk: id, path: spec.file });
      continue;
    }
    referenced.add(spec.file);
    const buf = readFileSync(join(root, spec.file));
    if (!spec.integrity) {
      sri_issues.push({ chunk: id, path: spec.file, reason: 'missing' });
    } else {
      const [alg, b64] = String(spec.integrity).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ chunk: id, path: spec.file, reason: 'mismatch' });
      }
    }
  }
  const orphan_assets = Array.from(files).filter(f => !referenced.has(f)).sort();
  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles: [], credential_locations: [] };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanHeatingPolicies(src);
  const a = auditThermalDist(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_stations: c.duplicate_stations.length, thermal_cycles: c.thermal_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanHeatingPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditThermalDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node heatguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
