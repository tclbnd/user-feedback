import { createHash } from "node:crypto";
import { readFileSync, readdirSync, lstatSync } from "node:fs";
import path from "node:path";
import { compare, object } from "./presentation.mjs";
import { mappedSecrets } from "./source-maps.mjs";

const posix = path.posix;
const safeFile = (name) => typeof name === "string" && !/[\\:%?#\x00-\x1f\x7f]/.test(name) &&
  name.split("/").every((part) => part && part !== "." && part !== "..");
const compareRows = (fields) => (a, b) => {
  for (const field of fields) {
    const order = compare(a[field], b[field]);
    if (order) return order;
  }
  return 0;
};

export function diskCatalog(root, base, manifest) {
  const descriptor = path.join(root, manifest);
  if (!lstatSync(descriptor).isFile()) throw new Error("manifest must be a regular file");
  const plan = JSON.parse(readFileSync(descriptor, "utf8"));
  if (!object(plan)) throw new Error("manifest must be an object");
  const files = new Set();
  const symlinks = new Set();
  const directories = [base];
  const baseStat = lstatSync(path.join(root, base), { throwIfNoEntry: false });
  if (baseStat?.isSymbolicLink()) symlinks.add(base);
  if (baseStat?.isDirectory()) {
    while (directories.length) {
      const directory = directories.pop();
      for (const entry of readdirSync(path.join(root, directory), { withFileTypes: true })) {
        const relative = directory + "/" + entry.name;
        if (entry.isDirectory()) directories.push(relative);
        else if (entry.isFile()) files.add(relative);
        else if (entry.isSymbolicLink()) symlinks.add(relative);
      }
    }
  }
  return { plan, files, symlinks, read: (file) => readFileSync(path.join(root, file)) };
}

const weight = new Map([["sha256", 1], ["sha384", 2], ["sha512", 3]]);
export function digest(algorithm, buffer) {
  return algorithm + "-" + createHash(algorithm).update(buffer).digest("base64");
}
function checkIntegrity(value, required, bytes) {
  let rank = 0;
  let algorithm;
  const expected = new Set();
  if (typeof value === "string") {
    for (const token of value.trim().split(/\s+/)) {
      const prefix = token.split("-", 1)[0];
      if (!token.includes("-") || !weight.has(prefix) || weight.get(prefix) < rank) continue;
      if (weight.get(prefix) > rank) expected.clear();
      rank = weight.get(prefix);
      algorithm = prefix;
      expected.add(token);
    }
  }
  if (rank && !expected.has(digest(algorithm, bytes()))) return "mismatch";
  if (required && rank < 2) return "weak_or_missing_sri";
  return "";
}

function compareCycle(a, b) {
  const length = Math.min(a.length, b.length);
  for (let index = 0; index < length; index++) {
    const order = compare(a[index], b[index]);
    if (order) return order;
  }
  return a.length - b.length;
}

// Enumerate every simple directed cycle.  Starting a DFS only at the
// lexicographically smallest node of each cycle gives the required rotation
// and prevents the same cycle from being reported from each of its nodes.
function cycles(nodes) {
  const result = [];
  const reported = new Set();
  const starts = [...nodes.keys()].sort(compare);

  for (const start of starts) {
    const path = [start];
    const visited = new Set(path);

    const visit = (node) => {
      for (const next of nodes.get(node) ?? []) {
        if (next === start) {
          const cycle = [...path, start];
          const signature = JSON.stringify(cycle);
          if (!reported.has(signature)) {
            reported.add(signature);
            result.push(cycle);
          }
        } else if (!visited.has(next) && compare(next, start) >= 0) {
          visited.add(next);
          path.push(next);
          visit(next);
          path.pop();
          visited.delete(next);
        }
      }
    };

    visit(start);
  }

  return result.sort(compareCycle);
}

export function inspect(catalog, entries) {
  const { files, read } = catalog;
  const symlinks = new Set(catalog.symlinks ?? []);
  const isSymlinkReference = (file) => {
    const parts = file.split("/");
    for (let length = 1; length <= parts.length; length++) {
      if (symlinks.has(parts.slice(0, length).join("/"))) return true;
    }
    return false;
  };
  const registered = new Set();
  const graph = new Map([...entries.keys()].map((key) => [key, new Set()]));
  const broken = new Map();
  const sri = [];
  function problem(entry, ref, reason) {
    broken.set(JSON.stringify([entry, ref, reason]), { entry, ref, reason });
  }
  for (const [key, { spec, prefix, required, refs }] of entries) {
    const file = spec.file;
    if (!safeFile(file) || !file.startsWith(prefix)) {
      problem(key, typeof file === "string" ? file : "", "invalid_path");
    } else if (isSymlinkReference(file)) {
      problem(key, file, "invalid_path");
    } else if (!files.has(file)) {
      problem(key, file, "missing_file");
    } else {
      registered.add(file);
      const reason = checkIntegrity(spec.integrity, required, () => read(file));
      if (reason) sri.push({ entry: key, file, reason });
    }
    for (const ref of refs) {
      if (entries.has(ref)) graph.get(key).add(ref);
      else problem(key, ref, "missing_key");
    }
  }
  const orphan = [];
  const findings = [];
  for (const file of [...files].sort(compare)) {
    if (!registered.has(file) && !file.endsWith(".map")) orphan.push(file);
    if (/\.(?:[cm]?js|css)$/.test(file)) {
      const fromFile = mappedSecrets(file, read(file).toString("utf8"),
        (relative) => files.has(relative) ? read(relative).toString("utf8") : null);
      for (const finding of fromFile) findings.push(finding);
    }
  }
  findings.sort(compareRows(["gen_file", "gen_line", "gen_col", "kind", "orig_source", "orig_line"]));
  return {
    ok: true,
    orphan_assets: orphan,
    broken_refs: [...broken.values()].sort(compareRows(["entry", "ref", "reason"])),
    sri_failures: sri.sort(compareRows(["entry", "file", "reason"])),
    import_cycles: cycles(graph),
    secret_findings: findings,
  };
}

export function fixtureBundle(source, contents) {
  const map = { version: 3, sources: [source], sourcesContent: [contents], names: [], mappings: "AAAA" };
  return Buffer.from("export const render = true;\n//# sourceMappingURL=data:application/json;base64," +
    Buffer.from(JSON.stringify(map)).toString("base64") + "\n");
}
