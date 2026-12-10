// Reserve portal distribution audit: recursive regular-file inventory,
// broken-ref / path-escape / symlink detection, strongest supported SRI
// verification, orphan assets (companion .map excluded), module cycles and
// PARK_KEY credential reverse tracing via SourceMap v3.

import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { createHash } from 'node:crypto';
import { enumerateCanonicalCycles } from './cycles.mjs';
import { strictBase64Decode, MapResolver, traceScriptCredentials } from './sourcemap.mjs';

export const MANIFEST_NAME = 'reserve-portal-manifest.json';
const SCRIPT_EXT = /\.(mjs|cjs|js)$/i;
const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

// Recursively list ordinary files (never follow symlinks, dirs or files).
// Returns Map<posixRelativePath, absolutePath>.
function walkRegularFiles(rootAbs) {
  const files = new Map();
  const walk = (dirAbs, relDir) => {
    let ents;
    try {
      ents = readdirSync(dirAbs, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of ents) {
      const rel = relDir ? `${relDir}/${ent.name}` : ent.name;
      const abs = join(dirAbs, ent.name);
      if (ent.isSymbolicLink()) continue; // do not follow symlink dirs/files
      if (ent.isDirectory()) walk(abs, rel);
      else if (ent.isFile()) files.set(rel, abs);
    }
  };
  walk(rootAbs, '');
  return files;
}

// Validate and normalize a manifest-declared relative POSIX path.
// Returns normalized rel path or null when the value is not a safe in-root
// relative path (absolute / drive / control chars / escape).
function normalizeDeclaredPath(p) {
  if (typeof p !== 'string' || p.length === 0) return null;
  if (p.includes('\0') || /[\x00-\x1f\x7f]/.test(p)) return null;
  if (p.includes('\\')) return null; // POSIX-only contract
  if (p.startsWith('/')) return null; // absolute POSIX
  if (/^[a-zA-Z]:[\\/]/.test(p)) return null; // Windows drive absolute
  const out = [];
  for (const part of p.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (out.length === 0) return null; // escapes root
      out.pop();
    } else {
      out.push(part);
    }
  }
  if (out.length === 0) return null;
  return out.join('/');
}

function evaluateIntegrity(integrity, body) {
  if (integrity === undefined || integrity === null) return 'missing';
  if (typeof integrity !== 'string') return 'malformed';
  const trimmed = integrity.trim();
  if (trimmed === '') return 'missing';
  const tokens = trimmed.split(/\s+/);
  let formatError = false;
  let weak = false;
  const strongGroups = new Map(); // alg -> canonical valid base64 values
  for (const token of tokens) {
    const dash = token.indexOf('-');
    if (dash <= 0 || dash === token.length - 1) { formatError = true; continue; }
    const alg = token.slice(0, dash).toLowerCase();
    const val = token.slice(dash + 1);
    if (alg === 'sha256' || alg === 'sha384' || alg === 'sha512') {
      const expectLen = alg === 'sha256' ? 32 : alg === 'sha384' ? 48 : 64;
      const bytes = strictBase64Decode(val);
      if (!bytes || bytes.length !== expectLen) { formatError = true; continue; }
      if (!strongGroups.has(alg)) strongGroups.set(alg, []);
      strongGroups.get(alg).push(val);
    } else {
      weak = true; // md5 / sha1 / other algorithms
    }
  }
  if (strongGroups.size > 0) {
    let bestAlg = null;
    let bestLevel = 0;
    for (const alg of strongGroups.keys()) {
      const level = alg === 'sha512' ? 3 : alg === 'sha384' ? 2 : 1;
      if (level > bestLevel) { bestLevel = level; bestAlg = alg; }
    }
    const actual = createHash(bestAlg).update(body).digest('base64');
    return strongGroups.get(bestAlg).includes(actual) ? null : 'mismatch';
  }
  return formatError ? 'malformed' : 'weak_algorithm';
}

export function auditReserveDist(directory) {
  const rootAbs = resolve(String(directory));
  const manifest = JSON.parse(readFileSync(join(rootAbs, MANIFEST_NAME), 'utf8'));
  const files = walkRegularFiles(rootAbs);

  const broken_refs = [];
  const brokenKeys = new Set();
  const addBroken = (chunk, path) => {
    const key = `${chunk}\u0000${path}`;
    if (brokenKeys.has(key)) return;
    brokenKeys.add(key);
    broken_refs.push({ chunk, path });
  };

  const referenced = new Set([MANIFEST_NAME]);
  const chunkInfo = new Map(); // id -> { fileRaw, fileRel|null, fileBroken, integrity, imports }
  const chunkIds = Object.keys(manifest.chunks || {});

  for (const id of chunkIds) {
    const spec = manifest.chunks[id];
    if (!spec || typeof spec !== 'object') { chunkInfo.set(id, { fileRaw: undefined, fileRel: null, integrity: undefined, imports: [] }); continue; }
    let fileRaw;
    let fileRel = null;
    let fileBroken = false;
    if ('file' in spec) {
      fileRaw = spec.file;
      if (typeof fileRaw !== 'string') {
        addBroken(id, fileRaw === null ? 'null' : String(fileRaw));
        fileBroken = true;
      } else {
        const norm = normalizeDeclaredPath(fileRaw);
        if (norm === null || !files.has(norm)) {
          addBroken(id, fileRaw); // illegal/escape/missing/symlink/non-regular
          fileBroken = true;
        } else {
          fileRel = norm;
          referenced.add(norm);
        }
      }
    }
    // assets: additional referenced files (never SRI-checked themselves).
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) {
        if (typeof asset !== 'string') { addBroken(id, asset === null ? 'null' : String(asset)); continue; }
        const norm = normalizeDeclaredPath(asset);
        if (norm === null || !files.has(norm)) addBroken(id, asset);
        else referenced.add(norm);
      }
    }
    chunkInfo.set(id, { fileRaw, fileRel, fileBroken, integrity: spec.integrity, imports: Array.isArray(spec.imports) ? spec.imports : [] });
  }

  // SRI issues (a file already reported broken is never re-reported here).
  const sri_issues = [];
  for (const id of chunkIds) {
    const info = chunkInfo.get(id);
    if (!info || info.fileRel === null || info.fileBroken) continue;
    const abs = files.get(info.fileRel);
    let body;
    try {
      body = readFileSync(abs);
    } catch {
      addBroken(id, info.fileRaw);
      continue;
    }
    const reason = evaluateIntegrity(info.integrity, body);
    if (reason) sri_issues.push({ chunk: id, path: info.fileRaw, reason });
  }
  sri_issues.sort((a, b) => cmpStr(a.chunk, b.chunk) || cmpStr(a.path, b.path));
  broken_refs.sort((a, b) => cmpStr(a.chunk, b.chunk) || cmpStr(a.path, b.path));

  // Orphan assets: regular files not referenced, excluding the manifest and
  // companion source maps (.map, case-insensitive).
  const orphan_assets = [];
  for (const rel of files.keys()) {
    if (rel === MANIFEST_NAME) continue;
    const base = rel.slice(rel.lastIndexOf('/') + 1).toLowerCase();
    if (base.endsWith('.map')) continue;
    if (referenced.has(rel)) continue;
    orphan_assets.push(rel);
  }
  orphan_assets.sort(cmpStr);

  // Module cycles from chunk imports (chunk ids or declared file paths).
  const idSet = new Set(chunkIds);
  const fileToId = new Map();
  for (const id of chunkIds) {
    const info = chunkInfo.get(id);
    if (info && typeof info.fileRaw === 'string') {
      const norm = normalizeDeclaredPath(info.fileRaw);
      if (norm) fileToId.set(norm, id);
    }
  }
  const modAdj = new Map();
  for (const id of chunkIds) {
    const info = chunkInfo.get(id);
    const edges = new Set();
    for (const imp of info.imports) {
      if (typeof imp !== 'string') continue;
      let target = null;
      if (idSet.has(imp)) target = imp;
      else {
        const norm = normalizeDeclaredPath(imp);
        if (norm && fileToId.has(norm)) target = fileToId.get(norm);
      }
      if (target) edges.add(target);
    }
    modAdj.set(id, Array.from(edges).sort(cmpStr));
  }
  const module_cycles = enumerateCanonicalCycles(chunkIds.slice().sort(cmpStr), modAdj);

  // Credential reverse tracing over referenced script files.
  const scriptRels = [];
  for (const rel of files.keys()) {
    if (SCRIPT_EXT.test(rel) && referenced.has(rel)) scriptRels.push(rel);
  }
  scriptRels.sort(cmpStr);
  const resolver = new MapResolver(rootAbs, files);
  const credential_locations = [];
  for (const rel of scriptRels) {
    const abs = files.get(rel);
    let src;
    try {
      src = readFileSync(abs, 'utf8');
    } catch {
      continue;
    }
    const entries = traceScriptCredentials(rel, src, resolver);
    for (const e of entries) credential_locations.push(e);
  }
  credential_locations.sort((a, b) =>
    cmpStr(a.file, b.file)
    || a.line - b.line
    || a.column - b.column
    || cmpStr(a.source ?? '', b.source ?? '')
    || (a.source_line ?? -1) - (b.source_line ?? -1)
    || (a.source_column ?? -1) - (b.source_column ?? -1));

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}
