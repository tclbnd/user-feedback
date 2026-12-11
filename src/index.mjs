import { readFileSync } from 'node:fs';
import { buildEvaluateResponse } from './protocol.mjs';
import { runBench, benchCliJson } from './bench.mjs';

export { parsePolicy, parsePolicies } from './policy.mjs';
export {
  evaluateRequest,
  evaluateRequestHeaders,
  adjudicatePolicy,
  CspKernelError,
} from './evaluate.mjs';
export { auditPolicies } from './audit.mjs';
export { runBench, benchCliJson, BENCH_POLICY_GROUPS, BENCH_DECISIONS } from './bench.mjs';
export { parseDocumentOrigin, parseAbsoluteUrl, resolveRequestUrl } from './url.mjs';
export { checksum16, sha256Base64, sha384Base64 } from './sha.mjs';
export { validateEvaluateInput, buildEvaluateResponse } from './protocol.mjs';
export { runCuratedChecks } from './curated.mjs';

const INVALID_LINE = '{"ok":false,"error":"INVALID"}\n';

function writeInvalid() {
  process.stdout.write(INVALID_LINE);
}

function runEvaluateCommand(filePath) {
  if (typeof filePath !== 'string' || filePath === '') {
    writeInvalid();
    return 1;
  }
  let text;
  try {
    text = readFileSync(filePath, 'utf8');
  } catch (_) {
    writeInvalid();
    return 1;
  }
  let raw;
  try {
    raw = JSON.parse(text.replace(/^﻿/, ''));
  } catch (_) {
    writeInvalid();
    return 1;
  }
  let built;
  try {
    built = buildEvaluateResponse(raw);
  } catch (_) {
    writeInvalid();
    return 1;
  }
  if (built.invalid) {
    writeInvalid();
    return 1;
  }
  process.stdout.write(JSON.stringify(built.response) + '\n');
  return 0;
}

function runBenchCommand() {
  let bench;
  try {
    bench = runBench();
  } catch (err) {
    process.stdout.write(
      JSON.stringify({ op: 'bench', ok: false, error: 'BENCH_FAILED', message: String(err && err.message || err) }) + '\n',
    );
    return 1;
  }
  process.stdout.write(JSON.stringify(benchCliJson(bench)) + '\n');
  return bench.ok ? 0 : 1;
}

// CLI entry used by bin/cspaudit.mjs. Returns the process exit code.
export function runEntry(argv) {
  const args = Array.isArray(argv) ? argv : [];
  const command = args[0];
  if (command === 'evaluate') {
    return runEvaluateCommand(args[1]);
  }
  if (command === 'bench') {
    return runBenchCommand();
  }
  writeInvalid();
  return 1;
}

