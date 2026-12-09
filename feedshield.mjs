import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function address(value) {
  return typeof value === 'string' && value.startsWith('https://');
}

function plainHtml(value) {
  return value.replace(/<(script|iframe)\b[^>]*>.*?<\/\1>/gi, '')
    .replace(/<!--.*?-->/gs, '').replace(/\s+on\w+="[^"]*"/gi, '');
}

function visit(value, blocked, inList) {
  if (Array.isArray(value)) return value.map(item => visit(item, blocked, inList));
  if (!value || typeof value !== 'object') return value;
  const result = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === '__proto__') {
      blocked.keys++;
    } else if (key === 'feedUrl' || key === 'mediaUrl' || (inList && key === 'url')) {
      if (address(item)) result[key] = item;
      else blocked.urls++;
    } else if ((key === 'cardHtml' || key === 'summaryHtml') && typeof item === 'string') {
      result[key] = plainHtml(item);
    } else {
      result[key] = visit(item, blocked, key === 'subscriptions' || key === 'attachments');
    }
  }
  return result;
}

export function clean(config) {
  const blocked = { urls: 0, keys: 0 };
  const copy = visit(config, blocked, false);
  const rule_cycles = [];
  for (const [channel, value] of Object.entries(copy.channels ?? {})) {
    for (const [name, target] of Object.entries(value.aliases ?? {})) {
      if (target === name) rule_cycles.push({ channel, cycle: [name, name] });
    }
  }
  return { ok: true, config: copy, blocked, rule_cycles };
}

export function audit(root) {
  const manifest = JSON.parse(readFileSync(join(root, 'feed-release.json'), 'utf8'));
  const used = new Set(['feed-release.json']);
  const broken_refs = [];
  const integrity_failures = [];
  const findings = [];

  for (const field of ['entries', 'modules']) {
    for (const [key, info] of Object.entries(manifest[field] ?? {})) {
      const owner = (field === 'entries' ? 'entry:' : 'module:') + key;
      const file = info.file ?? '';
      if (!file || !/^[a-z\d_./-]+$/i.test(file) || file.startsWith('/') ||
          file.split('/').some(part => part === '..' || part === '.')) {
        broken_refs.push({ owner, ref: file, reason: 'invalid_path' });
        continue;
      }
      const full = join(root, file);
      used.add(file);
      if (!existsSync(full)) {
        broken_refs.push({ owner, ref: file, reason: 'missing_file' });
        continue;
      }
      if (info.integrity?.startsWith('sha256-')) {
        const hash = createHash('sha256').update(readFileSync(full)).digest('base64');
        if (info.integrity !== 'sha256-' + hash) integrity_failures.push({ owner, file, reason: 'mismatch' });
      }
    }
  }

  for (const item of readdirSync(root, { withFileTypes: true })) {
    if (!item.isFile() || !item.name.endsWith('.js')) continue;
    const rows = readFileSync(join(root, item.name), 'utf8').split('\n');
    for (const [index, row] of rows.entries()) {
      const hit = /feed_preview_[a-f0-9]{16}/i.exec(row);
      if (hit) findings.push({ file: item.name, line: index + 1, column: hit.index + 1,
        source: null, source_line: null, source_column: null });
    }
  }
  const orphan_assets = readdirSync(root, { withFileTypes: true })
    .filter(item => item.isFile() && !used.has(item.name) && !item.name.endsWith('.map'))
    .map(item => item.name).sort();
  return { ok: true, orphan_assets, broken_refs, integrity_failures, import_cycles: [], findings };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [, , command, input] = process.argv;
  try {
    if (!input || (command !== 'clean' && command !== 'audit')) {
      throw new Error('usage: node feedshield.mjs (clean CONFIG | audit RELEASE_ROOT)');
    }
    console.log(JSON.stringify(command === 'clean' ? clean(JSON.parse(readFileSync(input, 'utf8'))) : audit(input)));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 1;
  }
}
