import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

function tidy(html) {
  return html.replace(/<script\b[^>]*>[^]*?<\/script>/gi, '')
    .replace(/\s+on\w+=(?:"[^"]*"|'[^']*')/gi, '');
}

function link(value) {
  return typeof value === 'string' && /^(https:\/\/|\/)/.test(value);
}

export function clean(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('expected an object');
  const config = JSON.parse(JSON.stringify(input));
  const blocked = { urls: 0, keys: 0 };
  delete config.__proto__;
  for (const locale of Object.values(config.locales || {})) {
    for (const article of locale.articles || []) {
      if (typeof article.body === 'string') article.body = tidy(article.body);
      for (const reference of article.references || []) {
        if (!link(reference.href)) {
          delete reference.href;
          blocked.urls++;
        }
      }
    }
    for (const [from, to] of Object.entries(locale.redirects || {})) {
      if (!link(to)) {
        delete locale.redirects[from];
        blocked.urls++;
      }
    }
  }
  const redirect_cycles = [];
  for (const locale of Object.values(config.locales || {})) {
    for (const [from, to] of Object.entries(locale.redirects || {})) {
      if (from === to) redirect_cycles.push([from, from]);
    }
  }
  return { ok: true, config, blocked, redirect_cycles };
}

export function audit(directory) {
  const manifest = JSON.parse(readFileSync(join(directory, 'help-release.json'), 'utf8'));
  const missing = [];
  const referenced = new Set();
  for (const [owner, path] of Object.entries(manifest.entrances || {})) {
    referenced.add(path);
    if (!existsSync(join(directory, path))) missing.push({ kind: 'entrance', owner, path });
  }
  for (const paths of Object.values(manifest.search || {})) {
    for (const path of paths) referenced.add(path);
  }
  for (const paths of Object.values(manifest.locales || {})) {
    for (const path of paths) referenced.add(path);
  }
  for (const path of manifest.assets || []) referenced.add(path);
  for (const [path, children] of Object.entries(manifest.modules || {})) {
    referenced.add(path);
    for (const child of children) referenced.add(child);
  }
  const orphans = readdirSync(directory, { withFileTypes: true })
    .filter(entry => entry.isFile() && entry.name !== 'help-release.json'
      && !entry.name.endsWith('.map') && !referenced.has(entry.name))
    .map(entry => entry.name).sort();
  const integrity = [];
  for (const [path, token] of Object.entries(manifest.integrity || {})) {
    if (!token.startsWith('sha256-') || !existsSync(join(directory, path))) continue;
    const actual = createHash('sha256').update(readFileSync(join(directory, path))).digest('base64');
    if (actual !== token.slice(7)) integrity.push({ path, status: 'mismatch' });
  }
  const module_cycles = [];
  const credentials = [];
  for (const path of Object.keys(manifest.modules || {}).sort()) {
    if (!path.endsWith('.js') || !existsSync(join(directory, path))) continue;
    const lines = readFileSync(join(directory, path), 'utf8').split('\n');
    for (const [index, line] of lines.entries()) {
      for (const match of line.matchAll(/\bHELP_DEMO_(?:TOKEN|KEY)_[a-z0-9]{12,48}\b/g)) {
        credentials.push({ file: path, line: index + 1, column: match.index + 1,
          source: null, source_line: null, source_column: null });
      }
    }
  }
  return { ok: true, missing, orphans, integrity, module_cycles, credentials };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const [command, target] = process.argv.slice(2);
    if (!target || !['clean', 'audit'].includes(command)) throw new Error('expected clean or audit');
    const result = command === 'clean' ? clean(JSON.parse(readFileSync(target, 'utf8'))) : audit(target);
    process.stdout.write(JSON.stringify(result) + '\n');
  } catch (error) {
    process.stdout.write(JSON.stringify({ ok: false, error: error.message }) + '\n');
    process.exitCode = 1;
  }
}
