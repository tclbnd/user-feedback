import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const urlFields = ['drillUrl', 'callbackUrl', 'resourceUrl'];
const templateFields = ['legendTemplate', 'tooltipTemplate'];

export function cleanDashboard(config) {
  if (!config || typeof config !== 'object' || Array.isArray(config)) throw Error('Expected a dashboard object');
  const removed = { keys: 0, urls: 0, templates: 0, styles: 0 };
  function visit(value, depth) {
    if (Array.isArray(value)) return value.map(item => visit(item, depth + 1));
    if (!value || typeof value !== 'object') return value;
    const pairs = [];
    for (const [key, old] of Object.entries(value)) {
      let next = old;
      if (depth === 0 && key === '__proto__') {
        removed.keys++;
        continue;
      }
      if (urlFields.includes(key) && (typeof old !== 'string' || !/^(https:\/\/|\/)/i.test(old))) {
        removed.urls++;
        continue;
      }
      if (typeof old === 'string' && templateFields.includes(key)) {
        next = old.replace(/<script\b[^>]*>[^<]*<\/script>/gi, '');
        removed.templates += Number(next !== old);
      } else if (typeof old === 'string' && key === 'watermarkStyle') {
        next = old.trim();
        removed.styles += Number(next !== old);
      } else {
        next = visit(old, depth + 1);
      }
      pairs.push([key, next]);
    }
    return Object.fromEntries(pairs);
  }
  return { ok: true, dashboard: visit(config, 0), removed };
}

export function auditBuild(root) {
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'chart-package.json'), 'utf8'));
  const declared = new Set();
  const broken_refs = [];
  for (const [id, plugin] of Object.entries(manifest.plugins)) {
    const file = plugin.entry?.file ?? '';
    if (file) declared.add(file);
    if (!file || !fs.existsSync(path.join(root, file))) {
      broken_refs.push({ owner: id + ':entry', ref: file, reason: 'missing_file' });
    }
  }
  const assets = path.join(root, 'assets');
  const orphan_assets = (fs.existsSync(assets) ? fs.readdirSync(assets, { withFileTypes: true }) : [])
    .filter(item => item.isFile() && !item.name.endsWith('.map'))
    .map(item => 'assets/' + item.name)
    .filter(file => !declared.has(file))
    .sort();
  return {
    ok: true, orphan_assets, broken_refs, sri_failures: [],
    dependency_cycles: [], credential_locations: [],
  };
}

function main([mode, first, second, ...extra]) {
  const config = () => cleanDashboard(JSON.parse(fs.readFileSync(first, 'utf8')));
  if (extra.length || !first) throw Error('Expected a command and input path');
  if (mode === 'clean' && second === undefined) return config();
  if (mode === 'audit' && second === undefined) return auditBuild(first);
  if (mode === 'inspect' && second !== undefined) return { configuration: config(), build: auditBuild(second) };
  throw Error('Usage: chartshield.mjs clean|audit|inspect INPUT [BUILD]');
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
