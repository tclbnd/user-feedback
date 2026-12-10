import { readFileSync } from 'node:fs';
import { cleanConfig } from './policy-clean.mjs';
import { auditPackage } from './audit-package.mjs';

const started = performance.now();
const readJson = file => JSON.parse(readFileSync(file, 'utf8'));

function printReport(report) {
  process.stdout.write(JSON.stringify(report, null, 2) + '\n');
}

function runClean(input) {
  return cleanConfig(readJson(input));
}

function runAudit(directory) {
  return auditPackage(directory);
}

function runBench(input, directory) {
  let cleanReport = runClean(input);
  const policyCount = Array.isArray(cleanReport.weather_config.alertPolicies)
    ? cleanReport.weather_config.alertPolicies.length
    : 0;
  const removed = cleanReport.removed;
  const duplicateCount = cleanReport.duplicate_bulletins.length;
  const cascadeCount = cleanReport.cascade_cycles.length;
  cleanReport = null;
  const release = runAudit(directory);
  const seconds = (performance.now() - started) / 1000;
  const rssBytes = process.resourceUsage().maxRSS * 1024;
  return {
    ok: true,
    policy_count: policyCount,
    removed,
    totals: {
      broken_refs: release.broken_refs.length,
      sri_issues: release.sri_issues.length,
      orphan_assets: release.orphan_assets.length,
      module_cycles: release.module_cycles.length,
      signing_exposures: release.signing_exposures.length,
      duplicate_bulletins: duplicateCount,
      cascade_cycles: cascadeCount,
    },
    seconds,
    rss_bytes: rssBytes,
  };
}

const [command, input, directory] = process.argv.slice(2);
try {
  if (command === 'clean') {
    if (!input) throw new Error('用法: node wxguard.mjs clean CONFIG');
    printReport(runClean(input));
  } else if (command === 'audit') {
    if (!input) throw new Error('用法: node wxguard.mjs audit DIRECTORY');
    printReport(runAudit(input));
  } else if (command === 'bench') {
    if (!input || !directory) throw new Error('用法: node wxguard.mjs bench CONFIG DIRECTORY');
    printReport(runBench(input, directory));
  } else {
    throw new Error('用法: node wxguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  }
} catch (error) {
  process.stderr.write(`wxguard: ${error.message}\n`);
  process.exitCode = 1;
}

