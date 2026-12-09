import { readdirSync, readFileSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";
import { join } from "node:path";
import { mapFor, originalAt } from "./source-map.mjs";

const DIGEST_LENGTHS = { "sha256-": 44, "sha384-": 64, "sha512-": 88 };
const DIGEST_NAMES = { "sha256-": "sha256", "sha384-": "sha384", "sha512-": "sha512" };
const BASE64_RE = /^[A-Za-z0-9+/]+={0,2}$/;
const JS_RE = /\.[cm]?js$/;
const MARK_RE = /\bMAP_MARK_[A-Z0-9_]+\b/g;

function walk(root) {
  const files = [];
  const visit = (dir, prefix) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.isSymbolicLink()) continue; // symlinks are never assets
      const rel = prefix ? prefix + "/" + entry.name : entry.name;
      if (entry.isDirectory()) {
        visit(join(dir, entry.name), rel);
      } else if (entry.isFile()) {
        files.push(rel);
      }
    }
  };
  visit(root, "");
  return files;
}

function wellFormedPath(path) {
  if (typeof path !== "string" || path.length === 0) return false;
  if (path.startsWith("/") || path.includes("\\")) return false;
  const parts = path.split("/");
  return parts.every(part => part.length > 0 && part !== "." && part !== "..");
}

function digestSpec(value) {
  if (typeof value !== "string") return null;
  for (const prefix of Object.keys(DIGEST_LENGTHS)) {
    if (value.startsWith(prefix)) {
      const body = value.slice(prefix.length);
      if (body.length === DIGEST_LENGTHS[prefix] && BASE64_RE.test(body)) {
        return { prefix, algo: DIGEST_NAMES[prefix] };
      }
      return null;
    }
  }
  return null;
}

// Enumerate every directed simple cycle (Johnson's algorithm).
function findCycles(graph) {
  const cycles = [];
  const nodes = [...graph.keys()].sort();

  const strongConnect = (subset) => {
    let index = 0;
    const stack = [];
    const onStack = new Set();
    const indices = new Map();
    const low = new Map();
    const sccs = [];
    const connect = (v) => {
      indices.set(v, index);
      low.set(v, index);
      index++;
      stack.push(v);
      onStack.add(v);
      for (const w of graph.get(v)) {
        if (!subset.has(w)) continue;
        if (!indices.has(w)) {
          connect(w);
          low.set(v, Math.min(low.get(v), low.get(w)));
        } else if (onStack.has(w)) {
          low.set(v, Math.min(low.get(v), indices.get(w)));
        }
      }
      if (low.get(v) === indices.get(v)) {
        const component = new Set();
        let w;
        do {
          w = stack.pop();
          onStack.delete(w);
          component.add(w);
        } while (w !== v);
        sccs.push(component);
      }
    };
    for (const v of subset) if (!indices.has(v)) connect(v);
    return sccs;
  };

  for (let startIndex = 0; startIndex < nodes.length; startIndex++) {
    const start = nodes[startIndex];
    const subset = new Set(nodes.slice(startIndex));
    const sccs = strongConnect(subset);
    const component = sccs
      .filter(set => set.has(start) && (set.size > 1 || graph.get(start).includes(start)))
      .sort((a, b) => b.size - a.size)[0];
    if (!component) continue;

    const blocked = new Set();
    const blockedMap = new Map([...component].map(v => [v, new Set()]));
    let path = [];

    const unblock = (u) => {
      blocked.delete(u);
      for (const w of blockedMap.get(u)) {
        blockedMap.get(u).delete(w);
        if (blocked.has(w)) unblock(w);
      }
    };

    const circuit = (v) => {
      let found = false;
      path.push(v);
      blocked.add(v);
      for (const w of graph.get(v)) {
        if (!component.has(w)) continue;
        if (w === start) {
          cycles.push([...path, start]);
          found = true;
        } else if (!blocked.has(w)) {
          if (circuit(w)) found = true;
        }
      }
      if (found) {
        unblock(v);
      } else {
        for (const w of graph.get(v)) {
          if (!component.has(w)) continue;
          blockedMap.get(w).add(v);
        }
      }
      path.pop();
      return found;
    };

    circuit(start);
  }
  return cycles;
}

function canonicalize(cycle) {
  const ring = cycle.slice(0, -1); // closing key duplicated at the end
  let minIndex = 0;
  for (let i = 1; i < ring.length; i++) {
    if (ring[i] < ring[minIndex]) minIndex = i;
  }
  const rotated = ring.slice(minIndex).concat(ring.slice(0, minIndex));
  rotated.push(rotated[0]);
  return rotated;
}

export function auditPackage(root) {
  const manifest = JSON.parse(readFileSync(join(root, "map-package.json"), "utf8"));
  const modules = manifest?.modules;
  if (!modules || typeof modules !== "object" || Array.isArray(modules)) {
    throw new Error("manifest modules must be an object");
  }
  const dist = join(root, "dist");
  const files = new Set(existsSync(dist) ? walk(dist) : []);
  const read = file => readFileSync(join(dist, file), "utf8");

  const issues = [];
  const seenIssues = new Set();
  const note = (code, module, path) => {
    const key = code + "\u0000" + (module ?? "") + "\u0000" + (path ?? "");
    if (seenIssues.has(key)) return;
    seenIssues.add(key);
    push(code, module, path);
  };

  const registered = new Set();
  const graph = new Map();

  const hashCache = new Map();
  const hashOf = (file, algo) => {
    const key = algo + ":" + file;
    if (!hashCache.has(key)) {
      const digest = createHash(algo).update(readFileSync(join(dist, file))).digest("base64");
      hashCache.set(key, algo + "-" + digest);
    }
    return hashCache.get(key);
  };

  for (const [module, item] of Object.entries(modules)) {
    const references = [];
    const critical = [];
    if (!item || typeof item !== "object" || Array.isArray(item) ||
        typeof item.entry !== "string" || !wellFormedPath(item.entry)) {
      note("bad-module", module, null);
      graph.set(module, []);
      continue;
    }
    graph.set(module, []);

    const addRef = (path, role, isCritical) => {
      if (!wellFormedPath(path)) {
        note("bad-path", module, typeof path === "string" ? path : null);
        return;
      }
      references.push([path, role, isCritical]);
      if (isCritical) critical.push(path);
    };

    addRef(item.entry, "entry", true);
    if ("style" in item && item.style !== undefined) addRef(item.style, "style", false);
    if ("sprite" in item && item.sprite !== undefined) {
      if (typeof item.sprite !== "string" || !wellFormedPath(item.sprite)) {
        note("bad-path", module, typeof item.sprite === "string" ? item.sprite : null);
      } else {
        addRef(item.sprite + ".json", "sprite", false);
        addRef(item.sprite + ".png", "sprite", false);
      }
    }
    for (const role of ["chunks", "assets"]) {
      const list = item[role];
      if (list === undefined) continue;
      if (!Array.isArray(list)) {
        note("bad-module", module, null);
        continue;
      }
      for (const path of list) addRef(path, role === "chunks" ? "chunk" : "asset", role === "chunks");
    }

    for (const [path, role, isCritical] of references) {
      registered.add(path);
      if (!files.has(path)) note("missing-" + role, module, path);
    }

    const deps = Array.isArray(item.deps) ? item.deps : [];
    if (!Array.isArray(item.deps) && item.deps !== undefined) note("bad-module", module, null);
    const depSet = new Set();
    for (const dep of deps) {
      if (typeof dep !== "string" || dep.length === 0) {
        note("bad-module", module, null);
        continue;
      }
      if (depSet.has(dep)) continue;
      depSet.add(dep);
      graph.get(module).push(dep);
      if (!Object.prototype.hasOwnProperty.call(modules, dep)) {
        note("missing-dependency", module, dep);
      }
    }

    const integrity = item.integrity;
    if (integrity !== undefined) {
      if (!integrity || typeof integrity !== "object" || Array.isArray(integrity)) {
        note("bad-module", module, null);
      } else {
        for (const [path, value] of Object.entries(integrity)) {
          if (!wellFormedPath(path)) {
            note("bad-path", module, path);
            continue;
          }
          const spec = digestSpec(value);
          if (!spec) {
            note("weak-digest", module, path);
            continue;
          }
          if (!files.has(path)) continue; // missing files already reported
          if (hashOf(path, spec.algo) !== value) {
            note("mismatch", module, path);
          }
        }
      }
    }
    for (const path of new Set(critical)) {
      const value = integrity?.[path];
      if (!files.has(path)) continue;
      if (!digestSpec(value)) note("weak-digest", module, path);
    }
  }

  // Orphan assets: ordinary files, at any depth, never referenced (excluding maps).
  for (const path of [...files].sort()) {
    if (path.endsWith(".map")) continue;
    if (!registered.has(path)) note("orphan", null, path);
  }

  // Dependency cycles: simple directed cycles, lexicographically canonicalized.
  const cycles = [...new Set(findCycles(graph).map(cycle => canonicalize(cycle).join("\u0000")))]
    .map(ring => ring.split("\u0000"))
    .sort((a, b) => {
      for (let i = 0; i < Math.max(a.length, b.length); i++) {
        if (a[i] === b[i]) continue;
        if (a[i] === undefined) return -1;
        if (b[i] === undefined) return 1;
        return a[i] < b[i] ? -1 : 1;
      }
      return 0;
    });

  // Synthetic release markers with source-map based original positions.
  const markers = [];
  for (const path of [...files].sort()) {
    if (path.endsWith(".map") || !JS_RE.test(path)) continue;
    const text = read(path);
    let map = null;
    try {
      map = mapFor(text, path, file => (files.has(file) ? read(file) : null));
    } catch {
      note("bad-map", null, path);
    }
    text.split("\n").forEach((line, lineIndex) => {
      for (const match of line.matchAll(MARK_RE)) {
        markers.push({
          path,
          token: match[0],
          line: lineIndex,
          column: match.index,
          original: originalAt(map, lineIndex, match.index),
        });
      }
    });
  }

  issues.sort((a, b) => {
    if (a.code !== b.code) return a.code < b.code ? -1 : 1;
    const am = a.module ?? "";
    const bm = b.module ?? "";
    if (am !== bm) return am < bm ? -1 : 1;
    const ap = a.path ?? "";
    const bp = b.path ?? "";
    return ap < bp ? -1 : ap > bp ? 1 : 0;
  });

  return { issues, cycles, markers };
}
