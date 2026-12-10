// 对外入口：读取工程目录、调用纯内存分析并返回报告。

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

import { analyzeReport, normalizeEntryPath } from './report.mjs';

export function collectSources(root) {
  const files = new Map();
  const walk = (relative) => {
    const here = relative ? join(root, relative) : root;
    for (const name of readdirSync(here).sort()) {
      if (name.startsWith('.') || name === 'node_modules') continue;
      const next = relative ? `${relative}/${name}` : name;
      if (statSync(join(root, next)).isDirectory()) {
        walk(next);
      } else if (next.endsWith('.mjs')) {
        files.set(next, readFileSync(join(root, next), 'utf8'));
      }
    }
  };
  walk('');
  return files;
}

export function readManifest(root) {
  try {
    return JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
  } catch {
    return {};
  }
}

export function analyze(options) {
  return analyzeReport(options);
}

export function analyzeDirectory(root, entries) {
  return analyze({
    files: collectSources(root),
    manifest: readManifest(root),
    entries,
  });
}

export { analyzeReport, normalizeEntryPath };
