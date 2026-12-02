import fs from "node:fs";
import { parseGguf } from "../src/gguf.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/inspect-gguf.mjs <model.gguf> [model2.gguf ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  try {
    const buf = fs.readFileSync(file);
    reports.push({ file, ...parseGguf(buf) });
  } catch (err) {
    hasError = true;
    reports.push({ file, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
