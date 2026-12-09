import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const https = /^https:\/\/[\w.-]+(?::\d+)?(?:[/?#]|$)/i;

function text(value = '') {
  return value.replace(/<!--[\s\S]*?-->|<(script|iframe)\b[^>]*>[\s\S]*?<\/\1>/gi, '')
    .replace(/<[^>]*>/g, tag => {
      if (/^<\/?(?:a|b|br|em|i|p|small|span|strong)>$/i.test(tag)) return tag;
      const link = /^<a href="(\/(?!\/)[\w/.-]*|#[\w-]+)">$/i.exec(tag);
      return link ? `<a href="${link[1]}">` : '';
    });
}

export function cleanTheme(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('Expected a theme object');
  const issues = [];
  const theme = {
    tokens: Object.fromEntries(Object.entries(input.tokens ?? {}).filter(
      ([key, value]) => /^--[a-z][a-z0-9-]*$/.test(key) && typeof value === 'string',
    )),
    fonts: {}, icons: {}, css: input.css ?? '', header: text(input.header), footer: text(input.footer),
  };
  for (const kind of ['fonts', 'icons']) {
    for (const [key, value] of Object.entries(input[kind] ?? {})) {
      if (/^[a-z][\w-]{0,62}$/i.test(key) && !['constructor', 'prototype'].includes(key)
          && typeof value === 'string' && https.test(value)) {
        theme[kind][key] = value;
      } else {
        issues.push({ path: `/${kind}/${key}`, code: 'invalid-asset' });
      }
    }
  }
  return { theme, issues };
}

export function auditBuild(root) {
  const manifest = readJson(join(root, 'manifest.json'));
  const files = new Set();
  function walk(dir = '') {
    for (const entry of readdirSync(join(root, dir), { withFileTypes: true })) {
      const file = dir ? `${dir}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(file);
      else if (entry.isFile()) files.add(file);
    }
  }
  walk();
  const declared = new Set(['manifest.json']);
  const missingFiles = [];
  const integrity = [];
  const entries = new Set(manifest.entries ?? []);
  for (const [module, asset] of Object.entries(manifest.modules ?? {}).sort()) {
    const { file, integrity: digest } = asset;
    declared.add(file);
    if (!files.has(file)) {
      missingFiles.push({ path: file, role: entries.has(module) ? 'entry' : 'module', module });
      continue;
    }
    if (!digest) {
      if (entries.has(module) || asset.critical) integrity.push({ module, status: 'missing' });
      continue;
    }
    const algorithm = /^(sha256|sha384|sha512)-/.exec(digest);
    const actual = algorithm && createHash(algorithm[1]).update(readFileSync(join(root, file))).digest('base64');
    const status = !algorithm ? 'unsupported' : digest === algorithm[0] + actual ? 'ok' : 'mismatch';
    integrity.push({ module, status });
  }
  for (const role of ['font', 'style', 'asset']) {
    for (const path of manifest[`${role}s`] ?? []) {
      declared.add(path);
      if (!files.has(path)) missingFiles.push({ path, role });
    }
  }
  const orphans = [...files].filter(file => !declared.has(file) && !file.endsWith('.map')).sort();
  return { orphans, missingFiles, missingDependencies: [], integrity, cycles: [], mappings: [] };
}

function bench() {
  const sample = readJson('examples/theme.json');
  const start = performance.now();
  for (let i = 0; i < 1000; i++) cleanTheme(sample);
  auditBuild('examples/build');
  return { configs: 1000, seconds: (performance.now() - start) / 1000, rss_bytes: process.resourceUsage().maxRSS * 1024 };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [command, input] = process.argv.slice(2);
  try {
    let result;
    if (command === 'clean' && input) result = cleanTheme(readJson(input));
    else if (command === 'audit' && input) result = auditBuild(input);
    else if (command === 'bench' && !input) result = bench();
    else throw new Error('Usage: themeshield.mjs clean <config> | audit <build> | bench');
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
