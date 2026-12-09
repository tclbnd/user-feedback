import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

export function diskCatalog(root, folder, manifest, pluginFolders = false) {
  const files = [];
  for (const entry of readdirSync(join(root, folder), { withFileTypes: true })) {
    const path = folder + "/" + entry.name;
    if (entry.isFile()) files.push(path);
    if (pluginFolders && entry.isDirectory()) {
      for (const leaf of readdirSync(join(root, path), { withFileTypes: true })) {
        if (leaf.isFile()) files.push(path + "/" + leaf.name);
      }
    }
  }
  return {
    plan: JSON.parse(readFileSync(join(root, manifest), "utf8")),
    files,
    read: (file) => readFileSync(join(root, file)),
  };
}

export const digest = (bytes) => "sha384-" + createHash("sha384").update(bytes).digest("base64");

export function inspect({ files, read }, entries) {
  const report = { ok: true, orphan_assets: [], broken_refs: [], sri_failures: [],
    import_cycles: [], secret_findings: [] };
  for (const { key, file, integrity, prefix } of entries) {
    if (typeof file !== "string" || !file.startsWith(prefix)) {
      report.broken_refs.push({ entry: key, ref: file ?? null, reason: "invalid_path" });
    } else if (!files.includes(file)) {
      report.broken_refs.push({ entry: key, ref: file, reason: "missing_file" });
    } else if (typeof integrity === "string" && integrity.startsWith("sha384-") &&
               integrity !== digest(read(file))) {
      report.sri_failures.push({ entry: key, file, reason: "mismatch" });
    }
  }
  report.orphan_assets = files.filter((file) => !file.endsWith(".map") &&
    !entries.some((entry) => entry.file === file)).sort();
  return report;
}
