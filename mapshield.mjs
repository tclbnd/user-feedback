import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { cleanStyle } from "./style.mjs";
import { auditPackage } from "./release.mjs";

export { cleanStyle, auditPackage };

function loadStyles(file) {
  const input = JSON.parse(readFileSync(file === "-" ? 0 : file, "utf8"));
  if (!Array.isArray(input?.styles)) throw new Error("styles must be an array");
  return input.styles.map(cleanStyle);
}

function main([command, first, second]) {
  switch (command) {
    case "clean": return loadStyles(first);
    case "audit": return auditPackage(first);
    case "inspect": return { styles: loadStyles(first), release: auditPackage(second) };
    default: throw new Error("usage: mapshield.mjs clean <json|-> | audit <dir> | inspect <json> <dir>");
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    process.stdout.write(JSON.stringify(main(process.argv.slice(2))) + "\n");
  } catch (error) {
    process.stderr.write(JSON.stringify({ error: error.message }) + "\n");
    process.exitCode = 1;
  }
}
