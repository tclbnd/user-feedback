import fs from "node:fs";
import path from "node:path";
import { verifySigV4 } from "../src/sigv4.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error("Usage: node bin/sigv4-verify.mjs <case.json> [case2.json ...]");
  process.exit(2);
}

const out = files.map((file) => {
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  const fallback = path.basename(file, path.extname(file));
  return verifySigV4({ ...raw, name: raw.name || fallback });
});

console.log(JSON.stringify(out, null, 2));
