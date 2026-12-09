import fs from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import { auditRelease, readManifest } from './release.mjs';
import { cleanMarkup, cleanStyle, list, publicUrl, record, reservedKey, stripReserved } from './policy.mjs';

const marker = /\bZQ_EDGE_FIXTURE_(API|SIGNING)_[A-Z0-9]{12}\b/g;
const routeId = /^[a-z][a-z0-9-]{0,47}$/;
const reservedHeaders = new Set([
  'x-forwarded-host', 'x-original-url', 'x-rewrite-url', 'x-forwarded-proto',
  'x-forwarded-for', 'forwarded', 'host', 'connection', 'transfer-encoding', 'content-length',
]);
const protectedPaths = ['/private', '/auth', '/account', '/session', '/admin'];
const varying = new Set(['accept-language', 'accept-encoding', 'accept']);
const publicDimensions = new Set(['edition', 'language', 'region', 'variant']);

function selector(value) {
  if (typeof value !== 'string' || !/^\/(?:[a-z\d_-][a-z\d_.-]*\/)*(?:[a-z\d_-][a-z\d_.-]*|\*)?$/i.test(value)
    || value === '/*') return null;
  return value.endsWith('*') ? { value: value.slice(0, -1), prefix: true } : { value, prefix: false };
}

function overlaps(left, right) {
  return left.value === right.value
    || (left.prefix && right.value.startsWith(left.value))
    || (right.prefix && left.value.startsWith(right.value));
}

function isSensitive(match) {
  const lower = { ...match, value: match.value.toLowerCase() };
  return protectedPaths.some(path => overlaps(lower, { value: path, prefix: false })
    || overlaps(lower, { value: path + '/', prefix: true }));
}

export function clean(input) {
  const { config, count } = stripReserved(input);
  const rejected = [];
  const routes = [];
  const guarded = [];
  const seen = new Set();
  for (const [index, route] of list(config.routes).entries()) {
    const match = selector(route?.from);
    const valid = record(route) && typeof route.id === 'string' && routeId.test(route.id)
      && !reservedKey(route.id) && !seen.has(route.id) && match
      && ['rewrite', 'redirect'].includes(route.mode) && ['public', 'authenticated', 'private'].includes(route.access);
    if (!valid) {
      rejected.push(`route:${index}:rule`);
      continue;
    }
    if (route.access !== 'public') guarded.push(match);
    if (route.mode !== 'rewrite' || !publicUrl(route.to)) {
      rejected.push(`route:${index}:target`);
      continue;
    }
    seen.add(route.id);
    routes.push({ id: route.id, from: route.from, mode: route.mode, to: route.to, access: route.access });
  }
  const cache = [];
  for (const [index, rule] of list(config.cache).entries()) {
    const match = selector(rule?.path);
    const vary = rule?.vary ?? [];
    const query = rule?.query ?? [];
    if (!match || match.prefix || isSensitive(match) || guarded.some(guard => overlaps(match, guard))
      || !Number.isInteger(rule.ttl) || rule.ttl < 1 || rule.ttl > 3600
      || !Array.isArray(vary) || vary.some(header => typeof header !== 'string' || !varying.has(header.toLowerCase()))
      || !Array.isArray(query) || query.some(name => typeof name !== 'string' || !publicDimensions.has(name.toLowerCase()))) {
      rejected.push(`cache:${index}:policy`);
      continue;
    }
    const dimensions = [...new Set(query.map(name => name.toLowerCase()))];
    cache.push({ path: rule.path, ttl: rule.ttl, vary: [...new Set(vary.map(header => header.toLowerCase()))],
      ...(rule.query != null ? { query: dimensions } : {}) });
  }
  const responseHeaders = Object.create(null);
  for (const [name, value] of Object.entries(record(config.responseHeaders) ? config.responseHeaders : {})) {
    const lower = name.toLowerCase();
    if (!/^[!#$%&'*+.^_`|~0-9a-z-]+$/i.test(name) || reservedHeaders.has(lower) || Object.hasOwn(responseHeaders, lower)
      || typeof value !== 'string' || /[\u0000-\u001f\u007f]/.test(value)) {
      rejected.push(`header:${name}`);
      continue;
    }
    responseHeaders[lower] = value;
  }
  const fallbacks = {};
  for (const name of ['403', '502', 'maintenance']) {
    const page = config.fallbacks?.[name];
    if (record(page)) fallbacks[name] = { markup: cleanMarkup(page.markup), style: cleanStyle(page.style) };
  }
  return { ok: true, routes, cache, responseHeaders, fallbacks, removed_keys: count, rejected };
}

function moduleUnit(id, row, required) {
  return { id, file: row?.file, digest: row?.integrity, required,
    dependencies: list(row?.imports).filter(key => typeof key === 'string') };
}

export function audit(root) {
  const manifest = readManifest(root, 'edge-release.json');
  const units = [moduleUnit('@worker', manifest.worker, true)];
  for (const [key, row] of Object.entries(record(manifest.middleware) ? manifest.middleware : {})) {
    if (routeId.test(key) && !reservedKey(key)) units.push(moduleUnit(key, row, row?.critical === true));
  }
  for (const [key, row] of Object.entries(record(manifest.assets) ? manifest.assets : {})) {
    if (routeId.test(key) && !reservedKey(key)) units.push(moduleUnit(`asset:${key}`, row, false));
  }
  return auditRelease(root, 'edge', units, marker);
}

function bench() {
  const start = performance.now();
  const root = fs.mkdtempSync(join(tmpdir(), 'edgeshield-'));
  try {
    const routes = Array.from({ length: 240 }, (_, id) => ({
      id: `district-${id}`, from: `/notice/${id}`, mode: 'rewrite', to: `https://bulletin.example.test/${id}`, access: 'public',
    }));
    const cache = routes.map(route => ({ path: route.from, ttl: 240, vary: ['Accept-Language'], query: ['Region', 'edition'] }));
    const fallbacks = { 502: { markup: '<p style="color: navy">Temporarily offline</p>', style: 'text-align: center' } };
    let retained = 0;
    for (let i = 0; i < 12; i++) retained += clean({ routes, cache, fallbacks }).routes.length;
    fs.mkdirSync(join(root, 'edge/maps'), { recursive: true });
    const source = { version: 3, sources: ['relay.ts'], sourcesContent: ['ZQ_EDGE_FIXTURE_API_SAMPLE000001'], mappings: 'AAAA' };
    fs.writeFileSync(join(root, 'edge/maps/relay.map'), JSON.stringify(source));
    const payload = '// local edge relay\n//# sourceMappingURL=maps/relay.map?version=2\n';
    const digest = 'sha384-' + createHash('sha384').update(payload).digest('base64');
    const middleware = {};
    for (let index = 0; index < 160; index++) {
      const file = `edge/relay-${index}.mjs`;
      fs.writeFileSync(join(root, file), payload);
      if (index > 0) middleware[`relay-${index}`] = { file, integrity: digest, critical: true,
        imports: index > 1 ? [`relay-${index - 1}`] : [] };
    }
    fs.writeFileSync(join(root, 'edge-release.json'), JSON.stringify({
      worker: { file: 'edge/relay-0.mjs', integrity: digest, imports: ['relay-159'] }, middleware,
    }));
    const result = audit(root);
    return { ok: true, retained, audited: 160, findings: result.secret_findings.length,
      elapsed_sec: (performance.now() - start) / 1000 };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function main() {
  const [command, input] = process.argv.slice(2);
  if (command === 'clean' && input) return clean(JSON.parse(fs.readFileSync(input, 'utf8')));
  if (command === 'audit' && input) return audit(input);
  if (command === 'bench' && !input) return bench();
  throw new Error('usage: edgeshield.mjs clean <config> | audit <directory> | bench');
}

if (process.argv[1] && fs.existsSync(process.argv[1]) && import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main()));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
