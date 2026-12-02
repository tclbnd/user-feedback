import fs from "node:fs";
import path from "node:path";
import { decodeSession } from "../src/qpack.mjs";

const args = process.argv.slice(2);
if (args.length === 0) {
  process.stderr.write("Usage: node bin/qpack-inspect.mjs <case.json> [case2.json ...]\n");
  process.exit(2);
}

const out = [];
for (const rawPath of args) {
  const payload = JSON.parse(fs.readFileSync(rawPath, "utf8"));
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error(`${rawPath}: root JSON must be an object`);
  }
  if (!payload.name) {
    payload.name = path.basename(rawPath, path.extname(rawPath));
  }
  out.push(decodeSession(payload));
}
process.stdout.write(JSON.stringify(out, null, 2) + "\n");
