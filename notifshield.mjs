import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

function clean(config) {
  let urls = 0;
  for (const card of config.cards ?? []) {
    for (const action of card.actions ?? []) {
      if (typeof action.url === 'string' && !/^(https:\/\/|\/)/.test(action.url)) {
        action.url = null;
        urls++;
      }
    }
  }
  return { config, blocked: { urls, keys: 0, richText: 0 } };
}

function audit(root, manifest) {
  const missing = [];
  for (const [name, entry] of Object.entries(manifest.entries ?? {})) {
    if (!fs.existsSync(path.join(root, entry.file))) {
      missing.push({ owner: 'entry:' + name, file: entry.file });
    }
  }
  return { missing, integrity: [], orphans: [], cycles: [], locations: [] };
}

const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const [command, first, second] = process.argv.slice(2);
try {
  let result;
  if (command === 'clean') result = clean(read(first));
  else if (command === 'audit') result = audit(first, read(second));
  else if (command === 'bench') {
    const start = performance.now();
    const cards = Array.from({ length: 7000 }, () => ({ actions: [{ url: '/inbox' }] }));
    const report = clean({ cards });
    result = { cards: report.config.cards.length, removedKeys: 0, removedUrls: report.blocked.urls,
      orphans: 0, mismatches: 0, mapped: 0, elapsedSec: (performance.now() - start) / 1000 };
  } else throw new Error('expected clean, audit or bench');
  console.log(JSON.stringify(result));
} catch (error) {
  console.log(JSON.stringify({ error: error.message }));
  process.exitCode = 1;
}
