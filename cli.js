#!/usr/bin/env node
import fs from "node:fs";
import { auditBuild } from "./trace.js";
import { normalizeDoc } from "./docnorm.js";
import { runBench } from "./bench.js";

const USAGE = "usage: node cli.js audit-build <dist_dir> | normalize <in.html> | bench";

function emit(value) {
  process.stdout.write(`${JSON.stringify(value)}\n`);
}

function main(argv) {
  const [command, target] = argv;
  if (command === "audit-build") {
    if (!target) throw new Error("audit-build needs a dist directory");
    emit(auditBuild(target));
    return;
  }
  if (command === "normalize") {
    if (!target) throw new Error("normalize needs an input document");
    const source = fs.readFileSync(target, "utf8");
    const first = normalizeDoc(source);
    const again = normalizeDoc(first.html);
    emit({
      ok: true,
      html: first.html,
      droppedTags: first.droppedTags,
      droppedAttrs: first.droppedAttrs,
      maxDepth: first.maxDepth,
      idempotent: again.html === first.html,
    });
    return;
  }
  if (command === "bench") {
    emit(runBench());
    return;
  }
  throw new Error(USAGE);
}

try {
  main(process.argv.slice(2));
} catch (error) {
  process.stderr.write(`${error && error.message ? error.message : error}\n`);
  process.exitCode = 2;
}
