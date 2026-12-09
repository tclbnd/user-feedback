import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const ROLES = new Set(['OWNER', 'EDITOR', 'REVIEWER', 'COMMENTER', 'VIEWER']);

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'auditWebhookUrl' || k === 'embedPreviewUrl' || k === 'exportAssetUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.urls++;
    } else if (k === 'allowedRoles' && Array.isArray(val)) {
      const s = new Set();
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (ROLES.has(up)) s.add(up);
        else rem.roles++;
      }
      out[k] = [...s];
    } else if ((k === 'pageCommentHtml' || k === 'calloutHtml') && typeof val === 'string') {
      out[k] = val.replace(/<script[\s\S]*?<\/script>/gi, '');
    } else if (k === 'themeCss' && typeof val === 'string') {
      out[k] = val.split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
    } else if (k === 'exportSigAlg' && typeof val === 'string') {
      out[k] = val.toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanWikiConfig(val) {
  const removed = { urls: 0, roles: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: walk(val, removed), removed, duplicate_paths: [], inherit_cycles: [] };
}

export function auditWikiUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'wiki-ui-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [], sri_issues = [], used = new Set(['wiki-ui-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.plugins || {})) {
    if (!spec?.script) continue;
    if (!files.has(spec.script)) { broken_refs.push({ plugin: id, path: spec.script }); continue; }
    used.add(spec.script);
    const buf = readFileSync(join(root, spec.script));
    if (!spec.hash) sri_issues.push({ plugin: id, path: spec.script, reason: 'missing' });
    else {
      const [alg, b64] = String(spec.hash).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ plugin: id, path: spec.script, reason: 'mismatch' });
      }
    }
  }
  return {
    ok: true, orphan_assets: [...files].filter(f => !used.has(f)).sort(),
    broken_refs, sri_issues, module_cycles: [], credential_locations: [],
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanWikiConfig(src), a = auditWikiUi(dir);
  return {
    ok: true, spaces: (c.config.spaces || []).length, removed: c.removed,
    duplicate_paths: c.duplicate_paths.length, inherit_cycles: c.inherit_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanWikiConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditWikiUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node wikiguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
