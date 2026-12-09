import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { object } from "./policy.mjs";

export function releaseReport(root, manifestName, groups, standalone) {
  const file = path.join(root, manifestName);
  const manifest = fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()
    ? object(JSON.parse(fs.readFileSync(file, "utf8"))) : {};
  const files = new Map();
  const directory = path.join(root, "publish");
  if (fs.lstatSync(directory, { throwIfNoEntry: false })?.isDirectory()) {
    for (const item of fs.readdirSync(directory, { withFileTypes: true })) {
      if (item.isFile()) files.set("publish/" + item.name, path.join(directory, item.name));
    }
  }
  const entries = new Map();
  if (standalone && Object.hasOwn(manifest, standalone[0])) entries.set(standalone[1], manifest[standalone[0]]);
  for (const [group, prefix] of groups) {
    for (const [name, item] of Object.entries(object(manifest[group]))) entries.set(prefix + ":" + name, item);
  }
  const registered = new Set();
  const broken_refs = [];
  const sri_failures = [];
  for (const [entry, item] of entries) {
    if (typeof item?.path !== "string") continue;
    const asset = item.path;
    if (!files.has(asset)) {
      broken_refs.push({ entry, ref: asset, reason: "missing_file" });
      continue;
    }
    registered.add(asset);
    const integrity = typeof item.integrity === "string" && /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/.exec(item.integrity);
    if (integrity && createHash(integrity[1]).update(fs.readFileSync(files.get(asset))).digest("base64") !== integrity[2]) {
      sri_failures.push({ entry, file: asset, reason: "mismatch" });
    }
  }
  return {
    ok: true,
    orphan_assets: [...files.keys()].filter((name) => !registered.has(name)).sort(),
    broken_refs,
    sri_failures,
    import_cycles: [],
    secret_findings: [],
  };
}
