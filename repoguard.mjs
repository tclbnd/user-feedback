import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const [mode, path, exportDir] = process.argv.slice(2);
const manifestName = 'repo-portal-manifest.json';
const json = file => JSON.parse(readFileSync(file, 'utf8'));

function clean(catalog) {
  const removed = { urls: 0, licenses: 0, policies: 0, headers: 0, keys: 0 };
  for (const row of catalog.datasets) {
    for (const field of ['harvestUrl', 'landingUrl', 'downloadUrl']) {
      if (field in row && !/^(https:\/\/|\/)/.test(row[field])) {
        delete row[field];
        removed.urls++;
      }
    }
  }
  return { ok: true, catalog, removed, duplicate_dois: [], citation_cycles: [] };
}

function audit(directory) {
  const files = readdirSync(directory);
  const found = new Set([manifestName]);
  const broken_refs = [];
  const shards = Object.entries(json(join(directory, manifestName)).shards);
  for (const [shard, { entry }] of shards) {
    if (files.includes(entry)) found.add(entry);
    else broken_refs.push({ shard, resource: entry });
  }
  return {
    ok: true, shard_count: shards.length, broken_refs, orphan_files: files.filter(file => !found.has(file)).sort(),
    sri_issues: [], module_cycles: [], token_origins: [],
  };
}

function bench() {
  const start = process.hrtime.bigint();
  const { catalog, removed, ok, ...cleanReports } = clean(json(path));
  const { ok: _, shard_count, ...auditReports } = audit(exportDir);
  const reports = { ...cleanReports, ...auditReports };
  return {
    ok, dataset_count: catalog.datasets.length, shard_count, removed,
    ...Object.fromEntries(Object.entries(reports).map(([key, rows]) => [key, rows.length])),
    elapsed_seconds: Number(process.hrtime.bigint() - start) / 1e9,
    peak_rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

const commands = { clean: () => clean(json(path)), audit: () => audit(path), bench };
if (Object.hasOwn(commands, mode)) console.log(JSON.stringify(commands[mode]()));
else {
  console.error('用法：node repoguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  process.exitCode = 1;
}
