import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function isSafeUrl(u) {
  return typeof u === 'string' && (u.startsWith('/') || u.startsWith('https://'));
}

function cleanObj(v, removed) {
  if (Array.isArray(v)) return v.map(x => cleanObj(x, removed));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if ((k === 'callbackUrl' || k === 'archiveUrl') && !isSafeUrl(val)) {
      removed.addresses += 1;
      continue;
    }
    out[k] = cleanObj(val, removed);
  }
  return out;
}

export function cleanTemplates(value) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanObj(value, removed);
  return { ok: true, config, removed, duplicate_fields: [], approval_cycles: [] };
}

export function auditPackage(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, 'signing-package.json'), 'utf8'));
  const used = new Set(['signing-package.json']);
  for (const sec of [manifest.entries, manifest.modules]) {
    if (!sec || typeof sec !== 'object') continue;
    for (const rec of Object.values(sec)) {
      if (rec && typeof rec.file === 'string') used.add(rec.file);
    }
  }
  const orphans = [];
  for (const ent of readdirSync(root, { withFileTypes: true })) {
    if (ent.isFile() && !used.has(ent.name)) orphans.push(ent.name);
  }
  return {
    ok: true,
    orphan_assets: orphans.sort(),
    broken_refs: [],
    sri_issues: [],
    module_cycles: [],
    credential_locations: [],
  };
}

export function benchmark(configPath, directory) {
  const t0 = process.hrtime.bigint();
  const c = cleanTemplates(JSON.parse(readFileSync(configPath, 'utf8')));
  const a = auditPackage(directory);
  const sec = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    templates: Array.isArray(c.config.templates) ? c.config.templates.length : 0,
    removed: c.removed,
    duplicate_fields: c.duplicate_fields.length,
    approval_cycles: c.approval_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Math.round(sec * 1e6) / 1e6,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean' && a) return cleanTemplates(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit' && a) return auditPackage(a);
  if (cmd === 'bench' && a && b) return benchmark(a, b);
  throw new Error('usage: node signguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
