import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { mapFor, originalAt } from "./source-map.mjs";

function list(root) {
  return readdirSync(root, { withFileTypes: true }).flatMap(item => {
    if (item.isFile()) return [item.name];
    if (!item.isDirectory()) return [];
    return readdirSync(join(root, item.name), { withFileTypes: true })
      .filter(child => child.isFile()).map(child => item.name + "/" + child.name);
  });
}

export function auditPackage(root) {
  const { modules } = JSON.parse(readFileSync(join(root, "map-package.json"), "utf8"));
  const dist = join(root, "dist");
  const issues = [], markers = [], registered = new Set();
  const files = new Set(list(dist));
  const read = file => readFileSync(join(dist, file), "utf8");
  for (const [module, item] of Object.entries(modules)) {
    const refs = [[item.entry, "entry"]];
    if (item.style) refs.push([item.style, "style"]);
    if (item.sprite) refs.push([item.sprite + ".json", "sprite"], [item.sprite + ".png", "sprite"]);
    for (const [path, role] of refs) {
      registered.add(path);
      if (!files.has(path)) issues.push({ code: "missing-" + role, module, path: path ?? null });
    }
  }
  for (const path of [...files].sort()) {
    if (path.endsWith(".map")) continue;
    if (!registered.has(path)) issues.push({ code: "orphan", module: null, path });
    if (!/\.[cm]?js$/.test(path)) continue;
    const text = read(path);
    let map;
    try { map = mapFor(text, path, file => files.has(file) ? read(file) : null); }
    catch { issues.push({ code: "bad-map", module: null, path }); }
    text.split("\n").forEach((line, index) => {
      for (const match of line.matchAll(/\bMAP_MARK_[A-Z0-9_]+\b/g)) {
        markers.push({ path, token: match[0], line: index, column: match.index,
          original: originalAt(map, index, match.index) });
      }
    });
  }
  return { issues, cycles: [], markers };
}
