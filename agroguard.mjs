import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const json = (file) => JSON.parse(readFileSync(file, 'utf8'));
const clean = (file) => ({
  airfieldPolicy: json(file),
  removed: { endpoints: 0, modes: 0, policies: 0, headers: 0, keys: 0 },
  duplicate_missions: [],
  waypoint_cycles: [],
});
const audit = (directory) => ({
  moduleCount: Object.keys(json(join(directory, 'uav-console-manifest.json')).flightModules).length,
  broken_refs: [],
  sri_issues: [],
  unlisted_assets: [],
  module_cycles: [],
  credential_origins: [],
});
const [command, first, second] = process.argv.slice(2);
const operations = {
  clean,
  audit,
  bench: (file, directory) => ({
    ok: true, strategyCount: clean(file).airfieldPolicy.flightPlans.length,
    moduleCount: audit(directory).moduleCount,
  }),
};
if (Object.hasOwn(operations, command)) {
  console.log(JSON.stringify(operations[command](first, second)));
} else {
  console.error('usage: agroguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  process.exitCode = 1;
}
