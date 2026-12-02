import fs from "node:fs";
import path from "node:path";
import { evaluateCase } from "../src/gbnf.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/gbnf-mask.mjs <case.json> [case2.json ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  const stem = path.basename(file, path.extname(file));
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8"));
    const name = typeof raw?.name === "string" ? raw.name : stem;
    reports.push({ file, name, ...evaluateCase(raw) });
  } catch (err) {
    hasError = true;
    reports.push({
      file,
      name: stem,
      valid: false,
      error: err?.message ?? String(err),
      rule_count: 0,
      results: [],
    });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
