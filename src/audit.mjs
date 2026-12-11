// High-risk configuration audit over the FULL policy set.
// Tags are collected as a set and returned in lexicographic order.
// See README section 5.

import { FALLBACK_CHAINS, AUDIT_TAGS } from './spec.mjs';
import { resolveChainDirective } from './policy.mjs';
import {
  parseSourceToken,
  findOverBroadScriptSource,
} from './source.mjs';

function isSoleNone(sources) {
  return Array.isArray(sources) && sources.length === 1 &&
    parseSourceToken(sources[0]).kind === 'none';
}

// A script-effective list that contains bare 'unsafe-inline' while carrying
// no nonce / hash / strict-dynamic marker (which would void the inline token).
function hasBareUnsafeInline(sources) {
  let unsafeInline = false;
  let trustMarker = false;
  for (const token of sources) {
    const d = parseSourceToken(token);
    if (d.kind === 'keyword' && d.name === 'unsafe-inline') unsafeInline = true;
    if (d.kind === 'nonce' || d.kind === 'hash' ||
        (d.kind === 'keyword' && d.name === 'strict-dynamic')) {
      trustMarker = true;
    }
  }
  return unsafeInline && !trustMarker;
}

// The two chains that can govern script execution (element-level and plain).
const SCRIPT_AUDIT_CHAINS = [
  FALLBACK_CHAINS.script,        // ['script-src','default-src']
  FALLBACK_CHAINS['script-elem'], // ['script-src-elem','script-src','default-src']
];

export function auditPolicies(parsedPolicies) {
  const tags = new Set();

  // MISSING_OBJECT_SRC: emitted when NO policy tightens object-src to
  // 'none', either explicitly or via a sole 'none' default-src fallback.
  const objectLocked = parsedPolicies.some((policy) => {
    const eff = resolveChainDirective(policy, FALLBACK_CHAINS.object);
    return !!eff && isSoleNone(eff.sources);
  });
  if (!objectLocked) tags.add('MISSING_OBJECT_SRC');

  // MISSING_BASE_URI: emitted when no policy declares base-uri at all.
  const hasBaseUri = parsedPolicies.some((policy) => policy.directives.has('base-uri'));
  if (!hasBaseUri) tags.add('MISSING_BASE_URI');

  for (const policy of parsedPolicies) {
    for (const chain of SCRIPT_AUDIT_CHAINS) {
      const eff = resolveChainDirective(policy, chain);
      if (!eff) continue;
      if (hasBareUnsafeInline(eff.sources)) tags.add('UNSAFE_INLINE_SCRIPT');
      if (findOverBroadScriptSource(eff.sources)) tags.add('WILDCARD_SCRIPT_HOST');
    }
  }

  return AUDIT_TAGS.filter((tag) => tags.has(tag));
}
