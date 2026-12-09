import fs from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { locate } from './source-maps.mjs';

const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
function compareRows(left, right) {
  for (let index = 0; index < Math.min(left.length, right.length); index++) {
    const order = compare(left[index], right[index]);
    if (order) return order;
  }
  return left.length - right.length;
}

export function readManifest(root, name) {
  const file = join(root, name);
  if (!fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()) throw new Error(`invalid manifest: ${name}`);
  const data = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (data === null || typeof data !== 'object' || Array.isArray(data)) throw new Error(`invalid manifest: ${name}`);
  return data;
}

function inventory(root, folder) {
  const files = new Map();
  const pending = [folder];
  while (pending.length) {
    const dir = pending.pop();
    const location = join(root, dir);
    const info = fs.lstatSync(location, { throwIfNoEntry: false });
    if (!info?.isDirectory()) continue;
    for (const item of fs.readdirSync(location, { withFileTypes: true })) {
      const path = dir + '/' + item.name;
      if (item.isDirectory()) pending.push(path);
      if (item.isFile()) files.set(path, join(root, path));
    }
  }
  return files;
}

function validPath(file, folder) {
  return typeof file === 'string' && file.startsWith(folder + '/')
    && file.split('/').every(part => /^[a-z0-9_.@-]+$/i.test(part) && part !== '.' && part !== '..');
}

function integrity(data, digest, required) {
  if (typeof digest === 'string') {
    const known = /^(sha256|sha384|sha512)-(.+)$/s.exec(digest);
    if (known) {
      const actual = createHash(known[1]).update(data).digest('base64');
      if (actual !== known[2]) return 'mismatch';
      if (required && known[1] === 'sha256') return 'weak_or_missing_sri';
      if (required && known[1] !== 'sha384' && known[1] !== 'sha512') return 'weak_or_missing_sri';
      return null;
    }
  }
  if (required) return 'weak_or_missing_sri';
  return null;
}

// Enumerate every simple directed cycle. Each cycle is rotated to start with
// its smallest key, repeats that key at the end, and cycles are de-duplicated
// and ordered lexicographically by their element arrays.
export function findCycles(graph) {
  const ids = [...graph.keys()].sort(compare);
  const canonical = new Map();
  const recordCycle = path => {
    let minimum = 0;
    for (let i = 1; i < path.length; i++) if (compare(path[i], path[minimum]) < 0) minimum = i;
    const rotated = [...path.slice(minimum), ...path.slice(0, minimum)];
    rotated.push(rotated[0]);
    canonical.set(JSON.stringify(rotated), rotated);
  };
  for (const start of ids) {
    const path = [start];
    const onPath = new Set([start]);
    const walk = node => {
      const neighbors = graph.get(node);
      if (!neighbors) return;
      for (const next of neighbors) {
        if (!graph.has(next)) continue; // Unregistered keys are reported as missing_key.
        if (next === start) {
          recordCycle(path);
        } else if (!onPath.has(next) && compare(next, start) >= 0) {
          onPath.add(next);
          path.push(next);
          walk(next);
          path.pop();
          onPath.delete(next);
        }
      }
    };
    walk(start);
  }
  return [...canonical.values()].sort(compareRows);
}

export function auditRelease(root, folder, units, marker) {
  const files = inventory(root, folder);
  const byKey = new Map();
  const registered = new Set();
  const broken = new Map();
  const sri = [];
  const issue = (id, ref, reason) => broken.set(JSON.stringify([id, ref, reason]), { id, ref, reason });
  const read = file => {
    const path = validPath(file, folder) && files.get(file);
    return path ? fs.readFileSync(path) : null;
  };

  for (const { id, file, digest, required, dependencies } of units) {
    if (byKey.has(id)) {
      issue(id, id, 'duplicate_key');
      continue;
    }
    byKey.set(id, Array.isArray(dependencies) ? dependencies : []);
    if (!validPath(file, folder)) {
      issue(id, typeof file === 'string' ? file : '', file == null ? 'missing_file' : 'invalid_path');
      continue;
    }
    registered.add(file);
    if (!files.has(file)) {
      issue(id, file, 'missing_file');
      continue;
    }
    const reason = integrity(read(file), digest, required);
    if (reason) sri.push({ id, file, reason });
  }

  // Dependency-key resolution and cycle graph.
  const graph = new Map();
  for (const [id, dependencies] of byKey) {
    const neighbors = [];
    for (const ref of dependencies) {
      if (typeof ref !== 'string') continue;
      if (!byKey.has(ref)) {
        issue(id, ref, 'missing_key');
      } else if (!neighbors.includes(ref)) {
        neighbors.push(ref);
      }
    }
    graph.set(id, neighbors);
  }
  const importCycles = findCycles(graph);

  const assets = [...files.keys()].sort(compare);
  const entries = assets.filter(file => /\.(?:mjs|cjs|js)$/i.test(file));
  const secretFindings = entries.flatMap(file => {
    const buffer = read(file);
    return buffer ? locate(file, buffer.toString('utf8'), read, marker) : [];
  });
  secretFindings.sort((a, b) => compareRows([
    a.generated.file, a.generated.line, a.generated.column,
    a.original.file, a.original.line, a.original.column, a.kind,
  ], [
    b.generated.file, b.generated.line, b.generated.column,
    b.original.file, b.original.line, b.original.column, b.kind,
  ]));

  return {
    ok: true,
    orphan_assets: assets.filter(file => !/\.map$/i.test(file) && !registered.has(file)),
    broken_refs: [...broken.values()].sort((a, b) => compareRows([a.id, a.ref, a.reason], [b.id, b.ref, b.reason])),
    sri_failures: sri.sort((a, b) => compareRows([a.id, a.file, a.reason], [b.id, b.file, b.reason])),
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}
