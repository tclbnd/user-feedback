import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { cleanBallastPolicies } from './lib/policies.mjs';
import { auditVesselDist } from './lib/audit.mjs';

export { cleanBallastPolicies, auditVesselDist };

export function benchmark(cfg, dir) {
  const t0 = process.hrtime.bigint();
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const c = cleanBallastPolicies(src);
  const a = auditVesselDist(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_vessels: c.duplicate_vessels.length, voyage_cycles: c.voyage_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanBallastPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditVesselDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node shipguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
