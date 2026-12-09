import fs from "node:fs";
import { join } from "node:path";
import { createHash } from "node:crypto";
import { locate } from "./source-maps.mjs";

const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
function compareRows(left, right) {
  for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
    const order = compare(left[index], right[index]);
    if (order) return order;
  }
  return left.length - right.length;
}

export function readManifest(root, name) {
  const file = join(root, name);
  if (!fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()) throw new Error("invalid manifest: " + name);
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  if (data === null || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("invalid manifest: " + name);
  }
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
      const path = dir + "/" + item.name;
      if (item.isDirectory()) pending.push(path);
      if (item.isFile()) files.set(path, join(root, path));
    }
  }
  return files;
}

function validPath(file, folder) {
  return typeof file === "string" && file.startsWith(folder + "/")
    && file.split("/").every((part) => /^[a-z0-9_.@-]+$/i.test(part) && part !== "." && part !== "..");
}

function integrity(data, digest, required) {
  const known = typeof digest === "string" ? /^(sha256|sha384|sha512)-([\s\S]*)$/.exec(digest) : null;
  if (known && createHash(known[1]).update(data).digest("base64") !== known[2]) return "mismatch";
  if (required && (!known || known[1] === "sha256")) return "weak_or_missing_sri";
  return null;
}

function canonicalCycle(cycle) {
  const body = cycle.slice(0, -1);
  let minimum = 0;
  for (let index = 1; index < body.length; index += 1) {
    if (body[index] < body[minimum]) minimum = index;
  }
  return body.slice(minimum).concat(body.slice(0, minimum)).concat([body[minimum]]);
}

function findImportCycles(byKey) {
  const adjacency = new Map();
  for (const [id, dependencies] of byKey) {
    const edges = [];
    for (const reference of dependencies) {
      if (byKey.has(reference) && !edges.includes(reference)) edges.push(reference);
    }
    adjacency.set(id, edges);
  }
  const cycles = new Map();
  const starts = [...adjacency.keys()].sort(compare);
  for (const start of starts) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (current) => {
      for (const next of adjacency.get(current) || []) {
        if (next === start) {
          const cycle = canonicalCycle(path.concat([start]));
          cycles.set(JSON.stringify(cycle), cycle);
        } else if (next > start && !onPath.has(next)) {
          onPath.add(next);
          path.push(next);
          dfs(next);
          path.pop();
          onPath.delete(next);
        }
      }
    };
    dfs(start);
  }
  return [...cycles.values()].sort(compareRows);
}

export function auditRelease(root, folder, units, marker) {
  const files = inventory(root, folder);
  const byKey = new Map();
  const registered = new Set();
  const broken = new Map();
  const sri = [];
  const issue = (id, ref, reason) => broken.set(JSON.stringify([id, ref, reason]), { id, ref, reason });
  const read = (file) => {
    const location = validPath(file, folder) ? files.get(file) : undefined;
    return location ? fs.readFileSync(location) : null;
  };

  for (const unit of units) {
    const { id, file, digest, required, dependencies } = unit;
    if (byKey.has(id)) {
      issue(id, id, "duplicate_key");
      continue;
    }
    byKey.set(id, dependencies);
    if (!validPath(file, folder)) {
      issue(id, typeof file === "string" ? file : "", file == null ? "missing_file" : "invalid_path");
      continue;
    }
    registered.add(file);
    if (!files.has(file)) {
      issue(id, file, "missing_file");
      continue;
    }
    const reason = integrity(read(file), digest, required);
    if (reason) sri.push({ id, file, reason });
  }

  for (const [id, dependencies] of byKey) {
    for (const reference of dependencies) {
      if (!byKey.has(reference)) issue(id, reference, "missing_key");
    }
  }

  const assets = [...files.keys()].sort(compare);
  const entries = assets.filter((file) => /\.(?:mjs|cjs|js)$/i.test(file));
  const secretFindings = entries.flatMap((file) => {
    const location = files.get(file);
    const code = location ? fs.readFileSync(location, "utf8") : null;
    if (code === null) return [];
    return locate(file, code, read, marker);
  });
  secretFindings.sort((left, right) => compareRows(
    [left.generated.file, left.generated.line, left.generated.column,
      left.original.file, left.original.line, left.original.column, left.kind],
    [right.generated.file, right.generated.line, right.generated.column,
      right.original.file, right.original.line, right.original.column, right.kind],
  ));

  return {
    ok: true,
    orphan_assets: assets.filter((file) => !/\.map$/i.test(file) && !registered.has(file)),
    broken_refs: [...broken.values()].sort((a, b) => compareRows([a.id, a.ref, a.reason], [b.id, b.ref, b.reason])),
    sri_failures: sri.sort((a, b) => compareRows([a.id, a.file, a.reason], [b.id, b.file, b.reason])),
    import_cycles: findImportCycles(byKey),
    secret_findings: secretFindings,
  };
}
