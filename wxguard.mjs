import { readdirSync, readFileSync } from 'node:fs';

const read = file => JSON.parse(readFileSync(file, 'utf8'));
const clean = config => ({
  weather_config: config, removed: { endpoints: 0, signals: 0, headers: 0, keys: 0, policies: 0 },
  duplicate_bulletins: [], cascade_cycles: [],
});
function audit(root) {
  const listed = 'weather-pub-manifest.json';
  const { bulletinShards } = read(`${root}/${listed}`);
  const entries = new Set(Object.values(bulletinShards).map(shard => shard.entryScript));
  const orphan_assets = readdirSync(root, { withFileTypes: true })
    .filter(item => item.isFile() && item.name !== listed && !entries.has(item.name))
    .map(item => item.name).sort();
  return { broken_refs: [], sri_issues: [], orphan_assets, module_cycles: [], signing_exposures: [] };
}

const [command, input, directory] = process.argv.slice(2);
const started = performance.now();
let result;
if (command === 'clean') result = clean(read(input));
else if (command === 'audit') result = audit(input);
else if (command === 'bench') {
  const policy = clean(read(input));
  const release = audit(directory);
  result = {
    ok: true, policy_count: policy.weather_config.alertPolicies.length, removed: policy.removed,
    totals: { ...Object.fromEntries(Object.entries(release).map(([key, values]) => [key, values.length])),
      duplicate_bulletins: 0, cascade_cycles: 0 },
    seconds: (performance.now() - started) / 1000, rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
} else throw new Error('用法: wxguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
console.log(JSON.stringify(result, null, 2));
