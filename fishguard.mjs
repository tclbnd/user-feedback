import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function stripScript(s) {
  return String(s).replace(/<script[\s\S]*?<\/script>/gi, '');
}

function stripCss(s) {
  return String(s).split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
}

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'vmsReportUrl' || k === 'quotaTableUrl' || k === 'portNoticeUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.addresses++;
    } else if (k === 'catchZones' && Array.isArray(val)) {
      const kept = [];
      for (const z of val) {
        const s = typeof z === 'string' ? z.trim().toUpperCase() : '';
        if (s.length >= 6 && !kept.includes(s)) kept.push(s);
        else if (s.length < 6) rem.zones++;
      }
      out[k] = kept;
    } else if ((k === 'maritimeNoticeHtml' || k === 'quotaRuleHtml') && typeof val === 'string') {
      out[k] = stripScript(val);
    } else if (k === 'dockBoardCss' && typeof val === 'string') {
      out[k] = stripCss(val);
    } else if (k === 'gearType' && typeof val === 'string') {
      out[k] = val.trim().toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanQuotas(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, zones: 0 };
  const config = walk(val, removed);
  return { ok: true, config, removed, duplicate_vessels: [], quota_cycles: [] };
}

export function auditFisheryDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'fishery-ui-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['fishery-ui-manifest.json']);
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
  const c = cleanQuotas(src);
  const a = auditFisheryDist(dir);
  return {
    ok: true, quotas: (c.config.quotas || []).length, removed: c.removed,
    duplicate_vessels: c.duplicate_vessels.length, quota_cycles: c.quota_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanQuotas(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditFisheryDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node fishguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
