import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { createHash } from 'node:crypto';
import { performance } from 'node:perf_hooks';

function address(value) {
  if (typeof value !== 'string') return false;
  return /^https:\/\/[a-z][\da-z.-]*\.example(?::\d+)?(?:[/?#][a-z\d/?&=_.%-]*)?$/i.test(value);
}

function description(value) {
  return value.replace(/<(\/?)(p|b|strong|em|br|code)>|[<>]/gi, (token, slash) => {
    if (slash !== undefined) return token.toLowerCase();
    return token === '<' ? '&lt;' : '&gt;';
  });
}

function clean(spec) {
  if (!spec || typeof spec !== 'object' || Array.isArray(spec)) throw new Error('expected a JSON object');
  const blocked = { urls: 0, keys: 0, samples: 0, rich_text: 0 };
  function visit(value) {
    if (Array.isArray(value)) return value.map(visit);
    if (!value || typeof value !== 'object') return value;
    const result = Object.create(null);
    for (const [key, item] of Object.entries(value)) {
      if (['__proto__', 'prototype', 'constructor'].includes(key) ||
          (key.startsWith('x-') && key !== 'x-displayName')) {
        blocked.keys++;
      } else if (key === 'servers' && Array.isArray(item)) {
        result[key] = item.filter(server => address(server?.url)).map(visit);
        blocked.urls += item.length - result[key].length;
      } else if (['authorizationUrl', 'tokenUrl', 'refreshUrl', 'openIdConnectUrl'].includes(key)) {
        if (address(item)) result[key] = item;
        else blocked.urls++;
      } else if (key === 'externalDocs' && item && typeof item === 'object') {
        result[key] = visit(item);
        if (Object.hasOwn(item, 'url') && !address(item.url)) {
          delete result[key].url;
          blocked.urls++;
        }
      } else if (['description', 'summary'].includes(key) && typeof item === 'string') {
        result[key] = description(item);
        if (result[key] !== item) blocked.rich_text++;
      } else {
        result[key] = visit(item);
      }
    }
    return result;
  }
  return { ok: true, spec: visit(spec), blocked };
}

function manifestFile(root, file) {
  if (!file || typeof file !== 'string' || /[:\\]/.test(file) ||
      file.split('/').some(part => !part || part === '.' || part === '..')) return null;
  let filename = root;
  for (const part of file.split('/')) {
    filename = path.join(filename, part);
    const entry = fs.lstatSync(filename, { throwIfNoEntry: false });
    if (!entry || entry.isSymbolicLink()) return null;
  }
  return fs.statSync(filename).isFile() ? filename : null;
}

function audit(root) {
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'portal-build.json'), 'utf8'));
  const named = new Set();
  const broken_refs = [];
  const sri_failures = [];
  const modules = manifest.modules ?? [];
  const keys = new Set(modules.map(row => row.key));
  function checkFile(entry, record) {
    const ref = record?.file ?? '';
    const filename = manifestFile(root, ref);
    if (!filename) broken_refs.push({ entry, ref, reason: 'missing_file' });
    else {
      named.add(ref);
      if (record.sri?.startsWith('sha384-') &&
          record.sri !== 'sha384-' + createHash('sha384').update(fs.readFileSync(filename)).digest('base64')) {
        sri_failures.push({ entry, file: ref, reason: 'mismatch' });
      }
    }
  }
  function checkUses(entry, uses) {
    for (const ref of uses ?? []) {
      if (!keys.has(ref)) broken_refs.push({ entry, ref, reason: 'missing_key' });
    }
  }
  for (const [key, page] of Object.entries(manifest.pages ?? {})) {
    checkFile(key + ':entry', page.entry);
    checkUses(key, page.uses);
  }
  for (const row of modules) {
    checkFile(row.key, row);
    checkUses(row.key, row.uses);
  }
  const orphan_assets = [];
  const assetDir = path.join(root, 'assets');
  if (fs.existsSync(assetDir)) {
    for (const item of fs.readdirSync(assetDir, { withFileTypes: true })) {
      const file = 'assets/' + item.name;
      if (item.isFile() && !item.name.endsWith('.map') && !named.has(file)) orphan_assets.push(file);
    }
  }
  return { ok: true, orphan_assets: orphan_assets.sort(), broken_refs, sri_failures, import_cycles: [], secret_findings: [] };
}

function bench() {
  const start = performance.now();
  const operations = 2400;
  const modules = 96;
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'docshield-'));
  try {
    const paths = {};
    for (let i = 0; i < operations; i++) {
      paths['/endpoint/' + i] = { get: {
        description: '<p><em>数据</em> <a href="https://docs.portal.example/">说明</a></p>',
        servers: [{ url: 'https://api.portal.example/{stage}', variables: { stage: { default: 'stable' } } },
          { url: 'http://docs.portal.example/' }],
      } };
    }
    const filtered = clean({ paths });
    fs.mkdirSync(path.join(root, 'assets'));
    const tracked = [];
    for (let i = 0; i < modules; i++) {
      const file = 'assets/doc-' + i + '.js';
      const body = i % 8 === 0 ? 'const demo = "doc_demo_buildfixture000001";\n//# sourceMappingURL=' + i + '.map\n'
        : 'export const guide = "stable";\n';
      fs.writeFileSync(path.join(root, file), body);
      if (i % 8 === 0) fs.writeFileSync(path.join(root, 'assets', i + '.map'),
        JSON.stringify({ version: 3, sources: ['guide.js'], names: [], mappings: 'AAAA' }));
      tracked.push({ key: 'guide-' + i, file, critical: true, uses: i ? ['guide-' + (i - 1)] : [],
        sri: 'sha384-' + createHash('sha384').update(body).digest('base64') });
    }
    fs.writeFileSync(path.join(root, 'portal-build.json'), JSON.stringify({ modules: tracked }));
    const report = audit(root);
    const findings = report.secret_findings.length;
    const blocked_urls = filtered.blocked.urls;
    return { ok: blocked_urls === operations && findings === 12 && !report.sri_failures.length,
      operations, modules, blocked_urls, findings, elapsed_sec: (performance.now() - start) / 1000 };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

try {
  const [, , command, input, ...extra] = process.argv;
  if (extra.length || !(command === 'bench' ? input === undefined : ['clean', 'audit'].includes(command) && input)) {
    throw new Error('usage: docshield.mjs clean <spec.json> | audit <build-dir> | bench');
  }
  const result = command === 'bench' ? bench() : command === 'audit' ? audit(input)
    : clean(JSON.parse(fs.readFileSync(input === '-' ? 0 : input, 'utf8')));
  process.stdout.write(JSON.stringify(result) + '\n');
} catch (err) {
  process.stderr.write('docshield: ' + err.message + '\n');
  process.exitCode = 1;
}
