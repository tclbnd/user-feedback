#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { evaluateCase } from "../src/unigram.mjs";

const args = process.argv.slice(2);
if (args.length === 0) {
  console.error("Usage: node bin/spm-encode.mjs <case.json> [more_cases.json ...]");
  process.exit(2);
}

const reports = [];
let allOk = true;
for (const file of args) {
  const stem = path.basename(file, path.extname(file));
  try {
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    const rep = evaluateCase(data, stem);
    reports.push(rep);
    if (!rep.valid) allOk = false;
  } catch (err) {
    reports.push({ name: stem, valid: false, error: `read error: ${err.message}`, results: [] });
    allOk = false;
  }
}
console.log(JSON.stringify(reports, null, 2));
process.exit(allOk ? 0 : 1);
