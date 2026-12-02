import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { renderChatTemplate } from "../src/engine.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/render-chat.mjs <case.json> [case2.json ...]");
  process.exit(2);
}

const reports = [];
let hasError = false;
for (const file of files) {
  let name = path.basename(file, path.extname(file));
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8"));
    if (typeof raw?.name === "string" && raw.name) name = raw.name;
    if (typeof raw?.template !== "string") throw new Error("Missing string 'template' field");
    const rendered = renderChatTemplate(raw.template, raw.context ?? {}, raw.options ?? {});
    const sha256_prefix = createHash("sha256").update(rendered, "utf8").digest("hex").slice(0, 16);
    reports.push({ file, name, valid: true, rendered, char_count: rendered.length, sha256_prefix });
  } catch (err) {
    hasError = true;
    reports.push({ file, name, valid: false, error: err?.message ?? String(err) });
  }
}

console.log(JSON.stringify(reports, null, 2));
if (hasError) process.exit(1);
