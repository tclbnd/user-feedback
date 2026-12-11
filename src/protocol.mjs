// Input protocol validation and evaluate-output construction (pure core;
// no filesystem / process access so it is trivially testable).

import { parseDocumentOrigin } from './url.mjs';
import { parsePolicies } from './policy.mjs';
import { evaluateRequest } from './evaluate.mjs';
import { auditPolicies } from './audit.mjs';
import { checksum16 } from './sha.mjs';
import { KIND_SET } from './spec.mjs';

export const INVALID_OUTPUT = { ok: false, error: 'INVALID' };

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

// Validate the parsed JSON input. Returns { ok: true, input } where input is
// the normalized/validated document, or { ok: false }.
export function validateEvaluateInput(raw) {
  if (!isPlainObject(raw)) return { ok: false };

  const origin = parseDocumentOrigin(raw.documentOrigin);
  if (!origin) return { ok: false };

  if (!Array.isArray(raw.policies) || raw.policies.length === 0) return { ok: false };
  for (const header of raw.policies) {
    if (typeof header !== 'string') return { ok: false };
  }

  if (!Array.isArray(raw.requests)) return { ok: false };
  for (const req of raw.requests) {
    if (!isPlainObject(req)) return { ok: false };
    if (typeof req.id !== 'string' || req.id.length === 0) return { ok: false };
    if (typeof req.kind !== 'string' || !KIND_SET.has(req.kind)) return { ok: false };
    if (req.url !== undefined && req.url !== null && typeof req.url !== 'string') {
      return { ok: false };
    }
    if (req.inline !== undefined && typeof req.inline !== 'boolean') return { ok: false };
    if (req.parserInserted !== undefined && typeof req.parserInserted !== 'boolean') {
      return { ok: false };
    }
    if (req.createdByTrusted !== undefined && typeof req.createdByTrusted !== 'boolean') {
      return { ok: false };
    }
    if (req.nonce !== undefined && typeof req.nonce !== 'string') return { ok: false };
    if (req.content !== undefined && typeof req.content !== 'string') return { ok: false };
  }

  return { ok: true, input: raw, origin };
}

function resultTranscript(results) {
  return results
    .map((r) => {
      const b = r.blocked_by;
      return `${r.id}|${r.allowed ? 1 : 0}|${b ? b.policy_index + '>' + b.directive : '-'}`;
    })
    .join('\n');
}

// Build the documented evaluate response object for a validated input.
export function buildEvaluateResponse(raw) {
  const validated = validateEvaluateInput(raw);
  if (!validated.ok) return { invalid: true };
  const { input, origin } = validated;

  const policies = parsePolicies(input.policies);
  const results = input.requests.map((req) => evaluateRequest(policies, req, origin));
  const audit = auditPolicies(policies);
  const checksum = checksum16(
    JSON.stringify({ d: origin.href, p: input.policies, r: resultTranscript(results) }),
  );

  return {
    invalid: false,
    response: {
      op: 'evaluate',
      ok: true,
      policy_count: policies.length,
      results,
      audit,
      checksum,
    },
  };
}
