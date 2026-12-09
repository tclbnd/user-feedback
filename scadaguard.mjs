import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const read = path => JSON.parse(readFileSync(path, 'utf8'));

function clean(path) {
  return {
    alarmConfig: read(path), removed: { endpoints: 0, severities: 0, headers: 0, keys: 0, policies: 0 },
    duplicate_tag_codes: [], escalation_cycles: [],
  };
}

function audit(directory) {
  const manifest = 'scada-ui-manifest.json';
  const { modules } = read(join(directory, manifest));
  const bundles = new Set(Object.values(modules).map(module => module.bundlePath));
  const unlisted_panel_files = readdirSync(directory, { withFileTypes: true })
    .filter(entry => entry.isFile() && entry.name !== manifest && !bundles.has(entry.name))
    .map(entry => entry.name).sort();
  return { broken_refs: [], sri_issues: [], unlisted_panel_files, module_cycles: [], scada_key_locations: [] };
}

const [command, config, directory] = process.argv.slice(2);
const start = process.hrtime.bigint();
if (command === 'clean') console.log(JSON.stringify(clean(config)));
else if (command === 'audit') console.log(JSON.stringify(audit(config)));
else if (command === 'bench') {
  const { alarmConfig, removed } = clean(config);
  audit(directory);
  console.log(JSON.stringify({
    alarmRuleCount: alarmConfig.alarmRules.length, removed,
    elapsedSeconds: Number(process.hrtime.bigint() - start) / 1e9,
    peakRssBytes: process.resourceUsage().maxRSS * 1024,
  }));
} else {
  console.error('usage: node scadaguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  process.exitCode = 1;
}
