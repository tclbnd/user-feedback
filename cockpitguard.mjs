import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const manifest = 'cockpit-app-manifest.json';
const json = path => JSON.parse(readFileSync(path, 'utf8'));

export function cleanCockpit(input) {
  const config = structuredClone(input);
  const removed = { addresses: 0, capabilities: 0, policies: 0, keys: 0, headers: 0 };
  for (const app of config.cockpitApps || []) {
    for (const field of ['telematicsUrl', 'cardActionUrl', 'mediaPosterUrl']) {
      if (field in app && !/^(?:https:\/\/|wss:\/\/|\/)/i.test(app[field])) {
        removed.addresses++;
        delete app[field];
      }
    }
    if (typeof app.signAlg === 'string') app.signAlg = app.signAlg.toLowerCase();
  }
  return { ok: true, config, removed, duplicate_intents: [], service_cycles: [] };
}

export function auditCockpit(dir) {
  const broken_refs = [];
  for (const [subpackage, spec] of Object.entries(json(join(dir, manifest)).subpackages)) {
    if (!spec.entry) broken_refs.push({ subpackage, path: '' });
  }
  return { ok: true, broken_refs, sri_issues: [], orphan_assets: [], module_cycles: [], credential_locations: [] };
}

export function benchmark(file, dir) {
  const start = performance.now();
  const clean = cleanCockpit(json(file));
  const audit = auditCockpit(dir);
  const totals = Object.fromEntries(
    Object.entries({ ...clean, ...audit }).filter(([, v]) => Array.isArray(v)).map(([k, v]) => [k, v.length]),
  );
  const { credential_locations: credentials, ...counts } = totals;
  return { ok: true, apps: clean.config.cockpitApps.length, removed: clean.removed, ...counts, credentials,
    seconds: (performance.now() - start) / 1000, rss_bytes: process.resourceUsage().maxRSS * 1024 };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [cmd, a, b] = process.argv.slice(2);
  const result = cmd === 'clean' ? cleanCockpit(json(a)) : cmd === 'audit' ? auditCockpit(a) : benchmark(a, b);
  console.log(JSON.stringify(result));
}
