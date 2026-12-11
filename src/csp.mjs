// Public kernel barrel: zero-dependency CSP multi-header parsing, request
// adjudication, risk audit and deterministic benchmark entry points.
//
// The CLI entry (bin/cspaudit.mjs -> src/index.mjs) adds filesystem and
// process handling on top of these pure modules.

export * from './spec.mjs';
export { parsePolicy, parsePolicies, resolveChainDirective } from './policy.mjs';
export {
  parseSourceToken,
  sourceListAllows,
  listContainsStrictDynamic,
  listHasTrustMarker,
  listContainsUnsafeInline,
  nonceMatchesSourceList,
  hashMatchesContent,
  findOverBroadScriptSource,
} from './source.mjs';
export {
  parseAbsoluteUrl,
  parseDocumentOrigin,
  resolveRequestUrl,
  effectivePort,
  defaultPortForScheme,
} from './url.mjs';
export {
  sha256Bytes,
  sha384Bytes,
  sha512Bytes,
  sha256Base64,
  sha384Base64,
  sha256Hex,
  checksum16,
  utf8Bytes,
  base64Encode,
} from './sha.mjs';
export {
  CspKernelError,
  adjudicatePolicy,
  evaluateRequest,
  evaluateRequestHeaders,
} from './evaluate.mjs';
export { auditPolicies } from './audit.mjs';
export { runCuratedChecks, CURATED_CASE_NAMES } from './curated.mjs';
export {
  runBench,
  benchCliJson,
  BENCH_POLICY_GROUPS,
  BENCH_DECISIONS,
} from './bench.mjs';
export {
  validateEvaluateInput,
  buildEvaluateResponse,
  INVALID_OUTPUT,
} from './protocol.mjs';
