import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { credentials } from './source-map.mjs';

export function audit(root) {
  const { modules } = JSON.parse(readFileSync(join(root, 'release.json'), 'utf8'));
  if (!modules || typeof modules !== 'object' || Array.isArray(modules)) {
    throw new Error('Expected modules object');
  }
  const dist = join(root, 'dist');
  const files = readdirSync(dist, { withFileTypes: true }).filter((entry) => entry.isFile())
    .map((entry) => entry.name).sort();
  const registered = new Set();
  const issues = [];
  const issue = (code, module, file) => issues.push({ code, module, file });
  for (const [key, spec] of Object.entries(modules)) {
    const assets = [['missing-entry', spec?.entry], ['missing-worker', spec?.worker]];
    for (const chunk of Array.isArray(spec?.chunks) ? spec.chunks : []) {
      assets.push(['missing-chunk', chunk?.file]);
    }
    for (const [missing, file] of assets) {
      if (!files.includes(file)) {
        issue(missing, key, file ?? null);
        continue;
      }
      registered.add(file);
      const integrity = spec?.integrity?.[file];
      if (typeof integrity === 'string' && integrity.startsWith('sha256-')) {
        const digest = createHash('sha256').update(readFileSync(join(dist, file))).digest('base64');
        if (integrity !== 'sha256-' + digest) issue('mismatch', key, file);
      }
    }
    for (const dependency of Array.isArray(spec?.imports) ? spec.imports : []) {
      if (!Object.hasOwn(modules, dependency)) issue('missing-dependency', key, dependency);
    }
  }
  const findings = [];
  for (const file of files) {
    if (!registered.has(file) && !file.endsWith('.map')) issue('orphan', null, file);
    if (/\.[cm]?js$/.test(file)) findings.push(...credentials(readFileSync(join(dist, file), 'utf8'), file));
  }
  return { issues, cycles: [], credentials: findings };
}
