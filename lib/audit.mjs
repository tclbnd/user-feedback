import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve, sep, posix } from 'node:path';
import { locateCredentials } from './sourcemap.mjs';

const STRONG = { sha256: 32, sha384: 48, sha512: 64 };

function walkFiles(root) {
  const out = [];
  const stack = [''];
  while (stack.length) {
    const rel = stack.pop();
    const abs = rel ? join(root, rel) : root;
    let entries;
    try {
      entries = readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const childRel = rel ? rel + '/' + ent.name : ent.name;
      if (ent.isDirectory()) {
        stack.push(childRel);
      } else if (ent.isFile()) {
        out.push(childRel);
      } else if (ent.isSymbolicLink()) {
        const absChild = join(root, childRel);
        try {
          if (statSync(absChild).isFile()) out.push(childRel);
        } catch {
          // dangling
        }
      }
    }
  }
  return out;
}

function normalizeRel(p) {
  if (typeof p !== 'string' || !p) return null;
  if (p.includes('\u0000')) return null;
  if (p.startsWith('/') || /^[a-zA-Z]:[\\/]/.test(p) || p.startsWith('\\')) return null;
  if (p.includes('\\')) return null;
  const segs = p.split('/');
  if (segs.some((s) => s === '..')) return null;
  const cleaned = segs.filter((s) => s !== '' && s !== '.');
  return cleaned.join('/');
}

function isWithin(root, rel) {
  const abs = resolve(root, rel);
  return abs === root || abs.startsWith(root + sep);
}

function b64DecodeStrict(b64, expectedBytes) {
  if (typeof b64 !== 'string' || b64.length === 0) return null;
  if (!/^[A-Za-z0-9+/]+(=+)?$/.test(b64)) return null;
  if (b64.length % 4 !== 0) return null;
  const padMatch = b64.match(/=+$/);
  const pad = padMatch ? padMatch[0].length : 0;
  if (pad > 2) return null;
  let buf;
  try {
    buf = Buffer.from(b64, 'base64');
  } catch {
    return null;
  }
  // verify canonical decode: re-encode must equal (normalized) input
  if (buf.toString('base64') !== b64) return null;
  if (expectedBytes !== undefined && buf.length !== expectedBytes) return null;
  return buf;
}

function checkIntegrity(buf, integrity) {
  if (!integrity || typeof integrity !== 'string') return { reason: 'missing' };
  const tokens = integrity.trim().split(/\s+/).filter(Boolean);
  if (!tokens.length) return { reason: 'missing' };
  let sawWeak = false;
  let sawMalformed = false;
  let sawStrongValid = false;
  let sawMismatch = false;
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0 || dash >= tok.length - 1) {
      sawMalformed = true;
      continue;
    }
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    if (alg.startsWith('sha') && !STRONG[alg]) {
      sawWeak = true;
      continue;
    }
    if (!alg.startsWith('sha')) {
      sawWeak = true;
      continue;
    }
    const expected = STRONG[alg];
    if (expected === undefined) {
      sawWeak = true;
      continue;
    }
    const decoded = b64DecodeStrict(b64, expected);
    if (!decoded) {
      sawMalformed = true;
      continue;
    }
    const computed = createHash(alg).update(buf).digest();
    if (!computed.equals(decoded)) {
      sawMismatch = true;
    } else {
      sawStrongValid = true;
    }
  }
  if (sawStrongValid) return null;
  if (sawMismatch) return { reason: 'mismatch' };
  if (sawMalformed) return { reason: 'malformed' };
  if (sawWeak) return { reason: 'weak_algorithm' };
  return { reason: 'malformed' };
}

function compareCycles(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return a.length - b.length;
}

function findCycles(graph) {  const nodes = Array.from(graph.keys()).sort();
  const cycles = [];
  const seen = new Set();
  const adjCache = new Map();
  const getAdj = (n) => {
    if (!adjCache.has(n)) adjCache.set(n, (graph.get(n) || []).slice().sort());
    return adjCache.get(n);
  };
  for (const start of nodes) {
    const stack = [[start, [start]]];
    while (stack.length) {
      const [node, path] = stack.pop();
      const adj = getAdj(node);
      for (let i = adj.length - 1; i >= 0; i--) {
        const nxt = adj[i];
        if (nxt === start) {
          if (path.length >= 2) {
            const key = path.slice().sort().join('\u0001') + '\u0002';
            if (!seen.has(key)) {
              seen.add(key);
              const len = path.length;
              let best = 0;
              for (let j = 1; j < len; j++) if (path[j] < path[best]) best = j;
              const rot = [];
              for (let j = 0; j < len; j++) rot.push(path[(best + j) % len]);
              rot.push(rot[0]);
              cycles.push(rot);
            }
          }
          continue;
        }
        if (path.includes(nxt)) continue;
        if (nxt < start) continue;
        stack.push([nxt, path.concat([nxt])]);
      }
    }
  }
  return cycles;
}

function isObj(v) {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function getChunks(manifest) {
  if (!isObj(manifest)) return {};
  if (isObj(manifest.chunks)) return manifest.chunks;
  return {};
}

export function auditVesselDist(dir) {
  const root = resolve(dir);
  const allFiles = walkFiles(root);
  const fileSet = new Set(allFiles);
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['vessel-app-manifest.json']);

  // Discover manifests: root plus any nested directory manifest.
  const manifestFiles = allFiles.filter((f) => f === 'vessel-app-manifest.json' || f.endsWith('/vessel-app-manifest.json'));
  const manifests = [];
  for (const mf of manifestFiles.sort()) {
    referenced.add(mf);
    let parsed;
    try {
      parsed = JSON.parse(readFileSync(join(root, mf), 'utf8'));
    } catch {
      continue;
    }
    const chunks = getChunks(parsed);
    if (!Object.keys(chunks).length) continue;
    manifests.push({ manifestFile: mf, dir: mf === 'vessel-app-manifest.json' ? '' : mf.slice(0, -'/vessel-app-manifest.json'.length), chunks });
  }
  if (!manifests.length) {
    // still return structure even if root manifest malformed/empty
    return { ok: true, orphan_assets: allFiles.filter((f) => !referenced.has(f) && !f.endsWith('.map')).sort(), broken_refs, sri_issues, module_cycles: [], credential_locations: [] };
  }

  const chunkFiles = new Map(); // file -> [chunkId]
  const chunkIds = [];

  const checkRef = (id, rawPath, baseDir) => {
    const relRaw = typeof rawPath === 'string' ? rawPath : String(rawPath);
    const rel = normalizeRel(relRaw);
    if (rel === null) {
      broken_refs.push({ chunk: id, path: relRaw });
      return null;
    }
    const joined = baseDir ? posix.join(baseDir, rel) : rel;
    const finalRel = normalizeRel(joined);
    if (finalRel === null || !isWithin(root, finalRel) || !fileSet.has(finalRel)) {
      broken_refs.push({ chunk: id, path: relRaw });
      return null;
    }
    referenced.add(finalRel);
    return finalRel;
  };

  for (const { dir: baseDir, chunks } of manifests) {
    for (const [id, spec] of Object.entries(chunks)) {
      chunkIds.push(id);
      if (!isObj(spec)) continue;
      const fileRel = checkRef(id, spec.file, baseDir);
      if (fileRel !== null) {
        if (!chunkFiles.has(fileRel)) chunkFiles.set(fileRel, []);
        chunkFiles.get(fileRel).push(id);
        const buf = readFileSync(join(root, fileRel));
        const res = checkIntegrity(buf, spec.integrity);
        if (res) sri_issues.push({ chunk: id, path: fileRel, reason: res.reason });
      }
      if (Array.isArray(spec.assets)) {
        for (const a of spec.assets) checkRef(id, a, baseDir);
      } else if (typeof spec.assets === 'string') {
        checkRef(id, spec.assets, baseDir);
      }
    }
  }

  const orphan_assets = allFiles
    .filter((f) => !referenced.has(f) && !f.endsWith('.map') && f !== 'vessel-app-manifest.json')
    .sort();

  // Module graph: union across all manifests.
  const graph = new Map();
  for (const id of chunkIds) graph.set(id, []);
  for (const { dir: baseDir, chunks } of manifests) {
    for (const [id, spec] of Object.entries(chunks)) {
      if (!isObj(spec) || !Array.isArray(spec.imports)) continue;
      const targets = graph.get(id);
      for (const imp of spec.imports) {
        let target = null;
        if (typeof imp === 'string') {
          if (chunks[imp]) target = imp;
          else {
            const rel = normalizeRel(imp);
            if (rel) {
              const joined = baseDir ? posix.join(baseDir, rel) : rel;
              const fr = normalizeRel(joined);
              if (fr && chunkFiles.has(fr)) target = chunkFiles.get(fr)[0];
            }
            if (!target && chunks[imp]) target = imp;
            if (!target) target = imp;
          }
        } else if (isObj(imp) && typeof imp.file === 'string') {
          const rel = normalizeRel(imp.file);
          if (rel) {
            const joined = baseDir ? posix.join(baseDir, rel) : rel;
            const fr = normalizeRel(joined);
            if (fr && chunkFiles.has(fr)) target = chunkFiles.get(fr)[0];
          }
          if (!target && typeof imp.id === 'string' && chunks[imp.id]) target = imp.id;
        }
        if (target !== null && target !== undefined) {
          if (!graph.has(target)) graph.set(target, []);
          if (!targets.includes(target)) targets.push(target);
        }
      }
    }
  }
  const module_cycles = findCycles(graph);
  module_cycles.sort(compareCycles);

  const credential_locations = [];
  for (const fileRel of chunkFiles.keys()) {
    if (!fileRel.endsWith('.map')) {
      const found = locateCredentials(root, fileRel);
      for (const c of found) credential_locations.push(c);
    }
  }
  credential_locations.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    if (a.column !== b.column) return a.column - b.column;
    return 0;
  });

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}
