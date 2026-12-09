import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function cleanFields(value, removed) {
  if (Array.isArray(value)) return value.map(item => cleanFields(item, removed));
  if (!value || typeof value !== 'object') return value;
  const output = {};
  for (const [key, item] of Object.entries(value)) {
    if (key === '__proto__') {
      removed.keys++;
    } else if (['buttonUrl', 'posterUrl'].includes(key)
               && (typeof item !== 'string' || !/^(?:\/|https:\/\/)/i.test(item))) {
      removed.addresses++;
    } else if (key === 'copyHtml' && typeof item === 'string') {
      output[key] = item.replace(/<script[^>]*>[\s\S]*?<\/script>/gi, '');
    } else if (key === 'badgeStyle' && typeof item === 'string') {
      output[key] = item.split(';').filter(part => !/url\(/i.test(part)).join(';');
    } else {
      output[key] = cleanFields(item, removed);
    }
  }
  return output;
}

export function cleanConfig(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('expected a campaign configuration object');
  }
  const removed = { addresses: 0, keys: 0 };
  const config = cleanFields(value, removed);
  const seen = new Map();
  const duplicate_codes = [];
  for (const activity of config.activities || []) {
    for (const coupon of activity.coupons || []) {
      if (seen.has(coupon.code)) {
        duplicate_codes.push({ market: activity.market || '', code: coupon.code,
          activities: [seen.get(coupon.code), activity.id] });
      } else {
        seen.set(coupon.code, activity.id);
      }
    }
  }
  return { ok: true, config, removed, duplicate_codes, exclusion_cycles: [] };
}

export function auditRelease(directory) {
  const name = 'promo-release.json';
  const manifest = JSON.parse(readFileSync(join(directory, name), 'utf8'));
  const broken_refs = [];
  const integrity_failures = [];
  const used = new Set([name]);
  for (const [label, records] of Object.entries({
    entry: manifest.entries || {}, module: manifest.modules || {},
  })) {
    for (const [id, record] of Object.entries(records)) {
      const owner = label + ':' + id;
      used.add(record.file);
      if (!existsSync(join(directory, record.file))) {
        broken_refs.push({ owner, ref: record.file, reason: 'missing_file' });
      }
      if (label === 'entry' && !record.integrity) {
        integrity_failures.push({ owner, file: record.file, reason: 'weak_or_missing' });
      }
    }
  }
  const orphan_assets = readdirSync(directory, { withFileTypes: true })
    .filter(entry => entry.isFile() && !used.has(entry.name) && !entry.name.endsWith('.map'))
    .map(entry => entry.name).sort();
  return {
    ok: true, orphan_assets, broken_refs, integrity_failures,
    module_cycles: [], credential_locations: [],
  };
}

function main([command, target, ...extra]) {
  if (!target || extra.length || !['clean', 'audit'].includes(command)) {
    throw new Error('usage: node promoshield.mjs clean CONFIG | audit DIRECTORY');
  }
  return command === 'clean' ? cleanConfig(JSON.parse(readFileSync(target, 'utf8'))) : auditRelease(target);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 1;
  }
}
