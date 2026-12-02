#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { evaluateSession } from "../src/dpop.mjs";

const files = process.argv.slice(2);
if (files.length === 0) {
  process.stderr.write("Usage: node bin/dpop-check.mjs <session.json> [more.json ...]\n");
  process.exit(2);
}

const out = files.map((file) => {
  const fallback = path.basename(file, path.extname(file));
  try {
    const spec = JSON.parse(fs.readFileSync(file, "utf8"));
    return evaluateSession(spec, fallback);
  } catch (err) {
    return {
      name: fallback,
      valid: false,
      accepted: 0,
      rejected: 1,
      results: [
        {
          id: "session",
          valid: false,
          jkt: null,
          alg: null,
          htm: null,
          htu: null,
          jti: null,
          error_code: "invalid_request",
          dpop_nonce: null,
          error: String(err?.message || err),
        },
      ],
    };
  }
});

process.stdout.write(`${JSON.stringify(out, null, 2)}\n`);
