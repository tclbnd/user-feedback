#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { IvfpqError, searchIvfpq } from "../src/ivfpq.mjs";

const args = process.argv.slice(2);
if (args.length === 0) {
  process.stderr.write("Usage: node bin/ivfpq-search.mjs <case.json> [case2.json ...]\n");
  process.exit(2);
}

const out = [];
let anyFailed = false;

for (const fileArg of args) {
  let fallback = path.parse(fileArg).name;
  try {
    const raw = fs.readFileSync(fileArg, "utf8");
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && typeof parsed.name === "string" && parsed.name.trim()) {
      fallback = parsed.name.trim();
    }
    out.push(searchIvfpq(parsed, fallback));
  } catch (err) {
    anyFailed = true;
    const msg = err instanceof IvfpqError || err instanceof Error ? err.message : String(err);
    out.push({ name: fallback, valid: false, error: msg, results: [] });
  }
}

process.stdout.write(`${JSON.stringify(out, null, 2)}\n`);
process.exit(anyFailed ? 1 : 0);
