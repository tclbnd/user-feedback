// Request adjudication kernel.
//
// A request is allowed for the whole policy set only when EVERY policy allows
// it (strict intersection). The first rejecting policy (lowest index) and its
// effective directive name are reported as blocked_by.

import {
  FALLBACK_CHAINS,
  NON_FETCH_KINDS,
  SCRIPT_KINDS,
  INLINE_CAPABLE_KINDS,
} from './spec.mjs';
import { resolveChainDirective, parsePolicy } from './policy.mjs';
import { resolveRequestUrl } from './url.mjs';
import {
  sourceListAllows,
  listHasTrustMarker,
  listContainsUnsafeInline,
  listContainsStrictDynamic,
  nonceMatchesSourceList,
  hashMatchesContent,
} from './source.mjs';

export class CspKernelError extends Error {
  constructor(code) {
    super(code);
    this.name = 'CspKernelError';
    this.code = code;
  }
}

// Inline script / style decision for one effective source list.
function adjudicateInline(sources, req) {
  // Any nonce / hash / strict-dynamic marker invalidates bare
  // 'unsafe-inline' in the same effective list.
  if (listHasTrustMarker(sources)) {
    if (nonceMatchesSourceList(sources, req.nonce)) return true;
    if (hashMatchesContent(sources, req.content)) return true;
    return false;
  }
  return listContainsUnsafeInline(sources);
}

// External script (kind script / script-elem, inline !== true).
function adjudicateExternalScript(sources, req, reqUrl, origin) {
  if (listContainsStrictDynamic(sources)) {
    // strict-dynamic: host sources, 'self' and scheme sources are ignored.
    if (nonceMatchesSourceList(sources, req.nonce)) return true;
    if (hashMatchesContent(sources, req.content)) return true;
    // Trust propagates only to parser-inserted === false scripts created by an
    // already trusted script (createdByTrusted === true).
    if (req.parserInserted === false && req.createdByTrusted === true) return true;
    return false;
  }
  // Without strict-dynamic: explicit nonce/hash first, then URL source match.
  if (nonceMatchesSourceList(sources, req.nonce)) return true;
  if (hashMatchesContent(sources, req.content)) return true;
  return sourceListAllows(sources, reqUrl, origin);
}

// Adjudicate one request against ONE parsed policy.
// Returns { allow: true } or { allow: false, directive }.
export function adjudicatePolicy(parsedPolicy, req, origin) {
  const chain = FALLBACK_CHAINS[req.kind];
  if (!chain) throw new CspKernelError('INVALID_KIND');

  const effective = resolveChainDirective(parsedPolicy, chain);

  if (!effective) {
    // Non-fetch directives that are not declared default to allow and never
    // consult default-src.
    if (NON_FETCH_KINDS.has(req.kind)) return { allow: true };
    // Fetch chain exhausted with no declared directive: empty source set has
    // no matchable expression -> deny; report the terminal fallback name.
    return { allow: false, directive: chain[chain.length - 1] };
  }

  const { name: directive, sources } = effective;
  const inline = req.inline === true && INLINE_CAPABLE_KINDS.has(req.kind);

  if (inline) {
    return adjudicateInline(sources, req)
      ? { allow: true, directive }
      : { allow: false, directive };
  }

  const reqUrl = resolveRequestUrl(req.url, origin);

  if (SCRIPT_KINDS.has(req.kind)) {
    return adjudicateExternalScript(sources, req, reqUrl, origin)
      ? { allow: true, directive }
      : { allow: false, directive };
  }

  // Styles loaded externally, workers, frames, images, connections, fonts,
  // objects and the navigation/embedding directives all match by URL against
  // their resolved chain list.
  return sourceListAllows(sources, reqUrl, origin)
    ? { allow: true, directive }
    : { allow: false, directive };
}

// Adjudicate against the full multi-policy intersection.
// policies must be parsed policy objects (see parsePolicies).
export function evaluateRequest(policies, req, origin) {
  for (let i = 0; i < policies.length; i += 1) {
    const decision = adjudicatePolicy(policies[i], req, origin);
    if (!decision.allow) {
      return {
        id: req.id,
        allowed: false,
        blocked_by: { policy_index: i, directive: decision.directive },
      };
    }
  }
  return { id: req.id, allowed: true, blocked_by: null };
}

// Convenience wrapper accepting raw policy header strings.
export function evaluateRequestHeaders(headers, req, origin) {
  const policies = headers.map((h) => parsePolicy(h));
  return evaluateRequest(policies, req, origin);
}
