import fs from "node:fs";
import { auditMcpSession } from "../src/router.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/mcp-audit.mjs <session.json> [session2.json ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  try {
    const raw = fs.readFileSync(file, "utf8");
    const session = JSON.parse(raw);
    reports.push({ file, ...auditMcpSession(session) });
  } catch (err) {
    hasError = true;
    reports.push({ file, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
