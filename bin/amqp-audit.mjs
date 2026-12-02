import fs from "node:fs";
import { parseAmqpStream } from "../src/amqp.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/amqp-audit.mjs <capture.amqp> [capture2.amqp ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  try {
    const buf = fs.readFileSync(file);
    reports.push({ file, ...parseAmqpStream(buf) });
  } catch (err) {
    hasError = true;
    reports.push({ file, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
