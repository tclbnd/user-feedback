import fs from "node:fs";
import { inspectSafetensors } from "../src/safetensors.mjs";

const args = process.argv.slice(2);
let previewLimit = 8;
const files = [];

for (let i = 0; i < args.length; i++) {
  if (args[i] === "--preview") {
    if (i + 1 >= args.length || !/^\d+$/.test(args[i + 1])) {
      console.error("Invalid --preview value");
      process.exit(2);
    }
    previewLimit = Number(args[++i]);
  } else if (args[i].startsWith("--")) {
    console.error(`Unknown option: ${args[i]}`);
    process.exit(2);
  } else {
    files.push(args[i]);
  }
}

if (files.length === 0) {
  console.error("Usage: node bin/sf-inspect.mjs [--preview N] <file.safetensors> [file2.safetensors ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  try {
    const buf = fs.readFileSync(file);
    reports.push({ file, ...inspectSafetensors(buf, { previewLimit }) });
  } catch (err) {
    hasError = true;
    reports.push({ file, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
