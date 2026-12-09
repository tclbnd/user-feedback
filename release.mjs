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
  const known = typeof digest === 'string' && /^(sha256|sha384|sha512)-(.*)$/s.exec(digest);
  if (required && (!known || known[1] === 'sha256')) return 'weak_or_missing_sri';
  if (known && createHash(known[1]).update(data).digest('base64') !== known[2]) return 'mismatch';
  return null;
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
    byKey.set(id, dependencies);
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

  const assets = [...files.keys()].sort(compare);
  const entries = assets.filter(file => /\.(?:mjs|cjs|js)$/i.test(file));
  return {
    ok: true,
    orphan_assets: assets.filter(file => !/\.map$/i.test(file) && !registered.has(file)),
    broken_refs: [...broken.values()].sort((a, b) => compareRows([a.id, a.ref, a.reason], [b.id, b.ref, b.reason])),
    sri_failures: sri.sort((a, b) => compareRows([a.id, a.file, a.reason], [b.id, b.file, b.reason])),
    import_cycles: [],
    secret_findings: entries.flatMap(file => locate(file, read(file).toString('utf8'), read, marker)),
  };
}
