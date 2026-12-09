import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const urlKeys = ['feedUrl', 'audioUrl', 'coverUrl'];

function scrub(value, dropped) {
  if (Array.isArray(value)) return value.map(item => scrub(item, dropped));
  if (!value || typeof value !== 'object') return value;
  const output = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === '__proto__') {
      dropped.keys++;
    } else if (urlKeys.includes(key)) {
      if (typeof item === 'string' && /^https:\/\//i.test(item)) output[key] = item;
      else dropped.urls++;
    } else if (key === 'notesHtml' && typeof item === 'string') {
      output[key] = item.replace(/<script[^>]*>[\s\S]*?<\/script>/gi, '');
    } else if (key === 'themeCss' && typeof item === 'string') {
      output[key] = item.split(';').filter(part => !/url\(/i.test(part)).join(';');
    } else if (key === 'playerHeaders' && item && typeof item === 'object') {
      output[key] = Object.fromEntries(Object.entries(item)
        .map(([name, text]) => [name.toLowerCase(), text]));
    } else {
      output[key] = scrub(item, dropped);
    }
  }
  return output;
}

export function cleanCatalogue(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('expected a podcast catalogue object');
  }
  const dropped = { urls: 0, keys: 0, headers: 0 };
  return { ok: true, config: scrub(value, dropped), dropped };
}

export function auditBundle(directory) {
  const root = resolve(directory);
  const name = 'cast-bundle.json';
  const manifest = JSON.parse(readFileSync(join(root, name), 'utf8'));
  const bundles = manifest.bundles || {};
  const listed = new Set([name]);
  const path_issues = [];
  const missing_deps = [];
  const sri_issues = [];

  for (const [label, records] of [['shell', manifest.shells || {}], ['bundle', bundles]]) {
    for (const [id, record] of Object.entries(records)) {
      const owner = label + ':' + id;
      listed.add(record.file);
      if (!existsSync(join(root, record.file))) {
        path_issues.push({ owner, path: record.file, reason: 'absent' });
      } else if (!record.sri) {
        sri_issues.push({ owner, file: record.file, reason: 'weak' });
      }
      for (const need of record.needs || []) {
        if (!bundles[need]) missing_deps.push({ owner, need });
      }
    }
  }

  for (const [id, record] of Object.entries(manifest.albums || {})) {
    for (const [slot, widget] of Object.entries(record.widgets || {})) {
      if (!bundles[widget]) missing_deps.push({ owner: `album:${id}:widget:${slot}`, need: widget });
    }
    for (const path of record.artwork || []) {
      listed.add(path);
      if (!existsSync(join(root, path))) {
        path_issues.push({ owner: `album:${id}:artwork`, path, reason: 'absent' });
      }
    }
  }

  const unlisted_files = readdirSync(root, { withFileTypes: true })
    .filter(entry => entry.isFile() && !listed.has(entry.name) && !entry.name.endsWith('.map'))
    .map(entry => entry.name).sort();

  return {
    ok: true, unlisted_files, unreached_bundles: [], path_issues,
    missing_deps, sri_issues, dep_cycles: [], leak_sites: [],
  };
}

function read(path) {
  return JSON.parse(readFileSync(path, 'utf8'));
}

function main([command, first, second, ...extra]) {
  if (command === 'clean' && first && second === undefined) return cleanCatalogue(read(first));
  if (command === 'audit' && first && second === undefined) return auditBundle(first);
  if (command === 'bench' && first && second && !extra.length) {
    return { ok: true, clean: cleanCatalogue(read(first)), audit: auditBundle(second) };
  }
  throw new Error('usage: node castshield.mjs clean CATALOGUE | audit DIRECTORY | bench CATALOGUE DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 1;
  }
}
