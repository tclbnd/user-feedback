import fs from "node:fs";
import path from "node:path";
import { evaluateCase } from "../src/c14n.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/c14n-xml.mjs <case.json> [case2.json ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  const stem = path.basename(file, path.extname(file));
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8"));
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      throw new Error("Case file must be a JSON object");
    }
    const rep = evaluateCase({ name: stem, ...raw });
    if (!rep.valid) hasError = true;
    reports.push(rep);
  } catch (err) {
    hasError = true;
    reports.push({ name: stem, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
