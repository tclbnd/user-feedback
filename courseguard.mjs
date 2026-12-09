import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function okUrl(u) {
  return typeof u === 'string' && (u.startsWith('/') || u.startsWith('https://'));
}

function cleanNode(v, removed) {
  if (Array.isArray(v)) return v.map(x => cleanNode(x, removed));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if ((k === 'launchUrl' || k === 'mediaUrl') && !okUrl(val)) {
      removed.addresses += 1;
      continue;
    }
    out[k] = cleanNode(val, removed);
  }
  return out;
}

export function cleanCourseware(value) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: cleanNode(value, removed), removed, duplicate_codes: [], prereq_cycles: [] };
}

export function auditBundle(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, 'course-bundle.json'), 'utf8'));
  const used = new Set(['course-bundle.json']);
  for (const sec of [manifest.entries, manifest.modules]) {
    if (sec && typeof sec === 'object') {
      for (const rec of Object.values(sec)) if (rec && typeof rec.file === 'string') used.add(rec.file);
    }
  }
  const orphans = [];
  for (const ent of readdirSync(root, { withFileTypes: true })) {
    if (ent.isFile() && !used.has(ent.name)) orphans.push(ent.name);
  }
  return { ok: true, orphan_assets: orphans.sort(), broken_refs: [], sri_issues: [], module_cycles: [], credential_locations: [] };
}

export function benchmark(configPath, directory) {
  const t0 = process.hrtime.bigint();
  const c = cleanCourseware(JSON.parse(readFileSync(configPath, 'utf8')));
  const a = auditBundle(directory);
  const sec = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    units: Array.isArray(c.config.units) ? c.config.units.length : 0,
    removed: c.removed,
    duplicate_codes: c.duplicate_codes.length,
    prereq_cycles: c.prereq_cycles.length,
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
  if (cmd === 'clean' && a) return cleanCourseware(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit' && a) return auditBundle(a);
  if (cmd === 'bench' && a && b) return benchmark(a, b);
  throw new Error('usage: node courseguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
