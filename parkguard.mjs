// parkguard — reserve infrared-camera policy hardening and portal dist
// audit / SourceMap v3 credential tracing. Zero third-party dependencies.
//
// Public contract (see README.md):
//   cleanReservePolicies(configObj) -> hardened policy result + topology
//   auditReserveDist(directory)     -> dist audit result
//   benchmark(configPath, directory)-> combined performance/RSS summary
// CLI: node parkguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

import { cleanReservePolicies } from './pg/policies.mjs';
import { auditReserveDist } from './pg/dist-audit.mjs';

export { cleanReservePolicies, auditReserveDist };

function cleanBenchSummary(configPath) {
  const src = JSON.parse(readFileSync(configPath, 'utf8'));
  const cleaned = cleanReservePolicies(src);
  return {
    policies: Array.isArray(cleaned.config?.policies) ? cleaned.config.policies.length : 0,
    removed: cleaned.removed,
    duplicate_cameras: cleaned.duplicate_cameras.length,
    patrol_cycles: cleaned.patrol_cycles.length,
  };
}

export function benchmark(configPath, directory) {
  const start = process.hrtime.bigint();
  // The clean phase runs in its own scope so the parsed/cleaned policy trees
  // become unreachable before the distribution audit allocates.
  const ps = cleanBenchSummary(configPath);
  const audited = auditReserveDist(directory);
  return {
    ok: true,
    ...ps,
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
  if (cmd === 'clean') return cleanReservePolicies(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditReserveDist(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node parkguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

// Run CLI only when invoked directly (preserves import safety and entry contract).
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
