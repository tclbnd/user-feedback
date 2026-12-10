import { readdirSync, readFileSync, statSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve as pathResolve, relative as pathRelative, join as pathJoin, sep as pathSep, posix as pathPosix } from 'node:path';
import { enumerateSimpleCycles, buildGraph } from './graph.mjs';
import { deepPercentDecode } from './url-guard.mjs';
import { collectSigningExposures } from './sourcemap.mjs';

export const MANIFEST_NAME = 'weather-pub-manifest.json';
const STRICT_B64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
const DIGEST_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };
const DIGEST_RANKS = { sha256: 1, sha384: 2, sha512: 3 };

export function walkOrdinaryFiles(root) {
  const files = [];
  const walk = dir => {
    let entries;
    try { entries = readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const entry of entries) {
      const abs = pathJoin(dir, entry.name);
      if (entry.isDirectory()) walk(abs);
      else if (entry.isFile()) files.push({ rel: pathRelative(root, abs).split(pathSep).join('/'), abs });
    }
  };
  walk(root);
  files.sort((a, b) => a.rel < b.rel ? -1 : a.rel > b.rel ? 1 : 0);
  return files;
}

function referenceOutputPath(ref) {
  return typeof ref === 'string' && ref.trim() !== '' ? ref : null;
}

function checkPackageReference(root, ref, fileMap) {
  if (typeof ref !== 'string' || ref.trim() === '') return { ok: false, outputPath: null };
  if (/[\x00-\x1F]/.test(ref)) return { ok: false, outputPath: ref };
  const normalized = ref.replace(/\\/g, '/');
  if (pathPosix.isAbsolute(normalized) || /^[a-z]:[\\/]/i.test(ref)) return { ok: false, outputPath: ref, outside: true };
  const decoded = deepPercentDecode(normalized);
  if (normalized.split('/').includes('..') || decoded.split('/').includes('..')) {
    return { ok: false, outputPath: ref, outside: true };
  }
  const abs = pathResolve(root, normalized);
  if (abs !== root && !abs.startsWith(root + pathSep)) return { ok: false, outputPath: ref, outside: true };
  let stat;
  try { stat = statSync(abs); } catch { return { ok: false, outputPath: ref, missing: true }; }
  if (!stat.isFile()) return { ok: false, outputPath: ref, missing: true };
  const rel = pathRelative(root, abs).split(pathSep).join('/');
  if (!fileMap.has(rel)) return { ok: false, outputPath: ref, missing: true };
  return { ok: true, abs, rel };
}

function digestTokens(digests) {
  if (typeof digests === 'string') return digests.trim() ? digests.trim().split(/\s+/) : [];
  if (Array.isArray(digests)) {
    return digests.filter(x => typeof x === 'string').flatMap(x => x.trim() ? x.trim().split(/\s+/) : []);
  }
  return [];
}

function validateSri(shardCode, entry, digests, issues) {
  const tokens = digestTokens(digests);
  if (!tokens.length) { issues.push({ shardCode, path: entry.rel, reason: 'missing' }); return; }
  let weak = false, malformed = false;
  const parsed = [];
  for (const token of tokens) {
    const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/i.exec(token);
    if (match) {
      const algorithm = match[1].toLowerCase();
      const encoded = match[2];
      if (!STRICT_B64.test(encoded)) { malformed = true; continue; }
      const bytes = Buffer.from(encoded, 'base64');
      if (bytes.length !== DIGEST_LENGTHS[algorithm] || bytes.toString('base64') !== encoded) { malformed = true; continue; }
      parsed.push({ algorithm, encoded, rank: DIGEST_RANKS[algorithm] });
      continue;
    }
    const prefix = /^([a-z0-9]+)-/i.exec(token);
    if (prefix && /^(sha1|md5|sha224)$/i.test(prefix[1])) weak = true;
    else malformed = true;
  }
  if (malformed) { issues.push({ shardCode, path: entry.rel, reason: 'malformed' }); return; }
  if (weak || !parsed.length) { issues.push({ shardCode, path: entry.rel, reason: weak ? 'weak_algorithm' : 'malformed' }); return; }
  let data;
  try { data = readFileSync(entry.abs); } catch { issues.push({ shardCode, path: entry.rel, reason: 'mismatch' }); return; }
  const strongest = Math.max(...parsed.map(x => x.rank));
  const candidates = parsed.filter(x => x.rank === strongest);
  const passed = candidates.some(candidate => createHash(candidate.algorithm).update(data).digest('base64') === candidate.encoded);
  if (!passed) issues.push({ shardCode, path: entry.rel, reason: 'mismatch' });
}

export function auditPackage(directory) {
  const root = pathResolve(directory);
  const files = walkOrdinaryFiles(root);
  const fileMap = new Map(files.map(file => [file.rel, file.abs]));
  let manifest;
  try { manifest = JSON.parse(readFileSync(pathJoin(root, MANIFEST_NAME), 'utf8')); }
  catch (error) { throw new Error(`无法读取发布清单 ${MANIFEST_NAME}: ${error.message}`); }
  const shards = isObject(manifest?.bulletinShards) ? manifest.bulletinShards : {};
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set();
  const pairs = [];

  for (const [shardCode, shard] of Object.entries(shards)) {
    const item = isObject(shard) ? shard : {};
    const entry = checkPackageReference(root, item.entryScript, fileMap);
    if (entry.ok) referenced.add(entry.rel);
    else broken_refs.push({ shardCode, path: referenceOutputPath(item.entryScript) });
    if (entry.ok) validateSri(shardCode, entry, item.digests, sri_issues);

    if (Array.isArray(item.supportFiles)) {
      for (const support of item.supportFiles) {
        const checked = checkPackageReference(root, support, fileMap);
        if (checked.ok) referenced.add(checked.rel);
        else broken_refs.push({ shardCode, path: referenceOutputPath(support) });
      }
    }
    if (Array.isArray(item.loadsShards)) {
      for (const target of item.loadsShards) pairs.push([shardCode, target]);
    }
  }

  const orphan_assets = files
    .map(file => file.rel)
    .filter(rel => rel !== MANIFEST_NAME && !rel.endsWith('.map') && !referenced.has(rel))
    .sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
  const module_cycles = enumerateSimpleCycles(buildGraph(pairs));
  const signing_exposures = collectSigningExposures(files, root);
  return { broken_refs, sri_issues, orphan_assets, module_cycles, signing_exposures };
}

function isObject(v) { return v !== null && typeof v === 'object'; }
