#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { AccEngine, benchmark } from "./engine.mjs";

export { AccEngine, benchmark };

function runFile(file) {
  const lines = fs.readFileSync(file, "utf8")
    .split(/\r?\n/)
    .filter((line) => line.trim());
  const engine = new AccEngine();
  for (const line of lines) {
    const response = engine.applyOp(JSON.parse(line));
    if (response !== null) console.log(JSON.stringify(response));
  }
}

function main() {
  const args = process.argv.slice(2);
  if (args[0] === "bench") {
    console.log(JSON.stringify(benchmark()));
    return;
  }
  if (args[0] === "run" && args[1]) {
    runFile(args[1]);
    return;
  }
  process.exit(1);
}

const entryPath = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (import.meta.url === pathToFileURL(entryPath).href) {
  main();
}
