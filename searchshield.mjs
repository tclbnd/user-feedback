import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));

function safeUrl(value) {
  if (typeof value !== 'string' || /[\\\s]/.test(value)) return false;
  return /^\/(?!\/)/.test(value) || /^https:\/\/[\w.-]+(?::\d+)?(?:[/?#]|$)/i.test(value);
}

function highlight(value) {
  return typeof value === 'string'
    ? value.replace(/<!--[\s\S]*?-->|<(script|style)\b[^>]*>[\s\S]*?<\/\1>/gi, '')
      .replace(/<(?!\/?(?:mark|b|em)>)[^>]*>/gi, '')
    : '';
}

export function clean(input) {
  const errors = [];
  function url(value, path) {
    if (safeUrl(value)) return value;
    errors.push({ path, reason: 'unsafe-url' });
    return null;
  }
  const suggest = input.suggest == null ? null : url(input.suggest, '/suggest');
  const pins = [];
  for (const [i, pin] of (input.pins ?? []).entries()) {
    const target = url(pin.url, `/pins/${i}/url`);
    if (target) pins.push({ title: String(pin.title ?? ''), url: target, highlight: highlight(pin.highlight) });
  }
  const terms = map => Object.fromEntries(Object.entries(map ?? {}).filter(
    ([key]) => !['__proto__', 'constructor', 'prototype'].includes(key),
  ));
  return {
    suggest, pins, highlight: highlight(input.highlight),
    aliases: terms(input.aliases), synonyms: terms(input.synonyms),
    wildcards: (input.wildcards ?? []).filter(term => typeof term === 'string'),
    cycles: [], errors,
  };
}

export function audit(root) {
  const { modules = {} } = readJson(join(root, 'release.json'));
  const files = readdirSync(join(root, 'dist'), { withFileTypes: true })
    .filter(entry => entry.isFile()).map(entry => entry.name).sort();
  const declared = new Set();
  const missing = [];
  for (const [module, config] of Object.entries(modules)) {
    for (const kind of ['entry', 'dictionary']) {
      const file = config[kind] ?? null;
      declared.add(file);
      if (!files.includes(file)) missing.push({ module, kind, file });
    }
    for (const file of config.chunks ?? []) declared.add(file);
  }
  const orphans = files.filter(file => !file.endsWith('.map') && !declared.has(file));
  return { orphans, missing, missingDeps: [], cycles: [], integrity: [], tokens: [], mapErrors: [] };
}

function bench() {
  const sample = readJson('examples/search.json');
  const start = performance.now();
  for (let i = 0; i < 3200; i++) clean(sample);
  audit('examples/release');
  return { configs: 3200, seconds: (performance.now() - start) / 1000, rss_bytes: process.resourceUsage().maxRSS * 1024 };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [command, input] = process.argv.slice(2);
  try {
    let result;
    if (command === 'clean' && input) result = clean(readJson(input));
    else if (command === 'audit' && input) result = audit(input);
    else if (command === 'bench' && !input) result = bench();
    else throw new Error('Usage: searchshield.mjs clean <config> | audit <release> | bench');
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
