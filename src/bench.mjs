// Built-in performance / determinism benchmark.
//
// Builds 500 deterministic multi-policy groups (2-4 headers each) and 5000
// resource decisions spanning fallback chains, strict-dynamic propagation,
// duplicate directives, wildcard hosts, default ports and path-prefix
// adversarial cases. Every decision is cross-checked against per-policy
// adjudication and a second deterministic pass; the fixed curated conformance
// suite is also executed. The transcript checksum is stable across runs.

import { parseDocumentOrigin, parseAbsoluteUrl } from './url.mjs';
import { parsePolicies } from './policy.mjs';
import { evaluateRequest, adjudicatePolicy } from './evaluate.mjs';
import { auditPolicies } from './audit.mjs';
import { checksum16, sha256Base64, sha384Base64 } from './sha.mjs';
import { runCuratedChecks } from './curated.mjs';
import { REQUEST_KINDS } from './spec.mjs';

export const BENCH_POLICY_GROUPS = 500;
export const BENCH_DECISIONS = 5000;
const REQUESTS_PER_GROUP = BENCH_DECISIONS / BENCH_POLICY_GROUPS; // 10

function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function nowMs() {
  if (typeof globalThis !== 'undefined' && globalThis.performance &&
      typeof globalThis.performance.now === 'function') {
    return globalThis.performance.now();
  }
  return Date.now();
}

function rssBytes() {
  try {
    if (typeof process !== 'undefined' && process && process.memoryUsage) {
      return process.memoryUsage().rss;
    }
  } catch (_) { /* non-Node runtime */ }
  return 0;
}

const ORIGIN_SPECS = [
  'https://portal.example.com',
  'https://app.example.com:8443',
  'http://legacy.example.com',
  'https://cdn.portal.example.com',
  'http://intranet.example.com:8080',
];

const CONTENT_POOL = [
  'console.log("bench-0")',
  'var trusted = true;',
  'fetch("/api/data")',
  'document.body.innerHTML = "";',
];

const URL_BANK = {
  script: [
    'https://portal.example.com/static/app.js',
    'https://portal.example.com/static2/app.js',
    'https://cdn.example.com/static/app.js',
    'https://cdn.example.com/static2/app.js',
    'https://cdn.example.com/js/a.js',
    'https://cdn.example.com/js/a.js.bak',
    'https://cdn.example.com/',
    'https://cdn.example.com/x.js',
    'https://a.cdn.example.com/lib.js',
    'https://x.y.cdn.example.com/deep.js',
    'https://cdn.example.evil.com/x.js',
    'https://whitelist.example/vendor.js',
    'https://evil.example/inject.js',
    'https://app.example.com:8443/boot.js',
    'https://portal.example.com:443/boot.js',
    'https://portal.example.com:9000/boot.js',
    'http://legacy.example.com/old.js',
    'https://legacy.example.com/up.js',
    'data:text/javascript,alert(1)',
    'blob:https://portal.example.com/uuid-1',
  ],
  'script-elem': [
    'https://portal.example.com/elem.js',
    'https://cdn.example.com/static/elem.js',
    'https://a.cdn.example/elem.js',
    'https://x.y.cdn.example/deep-elem.js',
    'https://whitelist.example/elem.js',
    'https://evil.example/elem.js',
  ],
  style: [
    'https://portal.example.com/styles/main.css',
    'https://cdn.example/static/theme.css',
    'https://cdn.example/static2/theme.css',
    'https://style.example/s.css',
    'https://def.example/s.css',
    'https://evil.example/x.css',
  ],
  'style-elem': [
    'https://portal.example.com/inline-link.css',
    'https://elem.example/e.css',
    'https://style.example/e.css',
    'https://def.example/e.css',
  ],
  img: [
    'https://img.example/a.png',
    'https://img.example:8443/a.png',
    'https://portal.example.com/img/x.png',
    'https://cdn.example/static/i.png',
    'https://cdn.example:443/static/i.png',
    'data:image/png;base64,iVBORw0KGgo=',
    'https://evil.example/track.png',
  ],
  connect: [
    'https://api.example/v1/data',
    'https://api.example:8443/v1/data',
    'https://portal.example.com/api',
    'https://portal.example:9000/api',
    'blob:https://portal.example.com/stream',
    'https://evil.example/exfil',
  ],
  font: [
    'https://fonts.example/f.woff2',
    'https://fonts.example:443/f.woff2',
    'https://portal.example.com/font.woff',
    'https://evil.example/f.ttf',
  ],
  frame: [
    'https://frame.example/f',
    'https://frame.example:8443/f',
    'https://child.example/child',
    'https://def.example/frame',
    'https://evil.example/frame',
  ],
  worker: [
    'https://worker.example/w.js',
    'https://worker.example:8443/w.js',
    'https://child.example/w.js',
    'https://script.example/w.js',
    'https://default.example/w.js',
    'https://portal.example.com/worker/w.js',
    'https://portal.example:8443/worker/w.js',
    'https://evil.example/w.js',
  ],
  object: [
    'https://plugins.example/p.swf',
    'https://object.example/o.jar',
    'https://evil.example/o.swf',
  ],
  'base-uri': [
    'https://portal.example.com/base',
    'https://ok.example/base',
    'https://evil.example/base',
  ],
  'form-action': [
    'https://portal.example.com/submit',
    'https://ok.example/post',
    'https://default.example/submit',
    'https://evil.example/submit',
  ],
  'frame-ancestors': [
    'https://portal.example.com/',
    'https://trusted-parent.example/',
    'https://evil.example/parent',
  ],
};

function pick(rng, arr) {
  return arr[Math.floor(rng() * arr.length)];
}

function maybe(rng, p) {
  return rng() < p;
}

// Build one deterministic multi-policy group.
function buildGroup(g) {
  const rng = mulberry32(0x517cc1b7 ^ Math.imul(g + 1, 0x9e3779b9));
  const originSpec = ORIGIN_SPECS[g % ORIGIN_SPECS.length];
  const origin = parseDocumentOrigin(originSpec);
  const groupNonce = 'g' + g + 'nonce';
  const content = CONTENT_POOL[g % CONTENT_POOL.length];
  const h256 = sha256Base64(content);
  const h384 = sha384Base64(content);

  const scriptSourcePool = [
    "'self'", "'unsafe-inline'", "'strict-dynamic'",
    `'nonce-${groupNonce}'`,
    `'sha256-${h256}'`,
    `'sha384-${h384}'`,
    'https://portal.example.com',
    'https://cdn.example',
    'https://*.cdn.example',
    'https://whitelist.example',
    'https://cdn.example/static/',
    'https://cdn.example/js/a.js',
    'https://app.example.com:8443',
    'https://portal.example.com:*',
    'http:', 'https:', 'data:', '*',
    'https://specific.example',
  ];
  const styleSourcePool = [
    "'self'", "'unsafe-inline'", `'nonce-${groupNonce}-style'`,
    `'sha256-${h256}'`,
    'https://portal.example.com', 'https://cdn.example/static/',
    'https://style.example', 'https://elem.example', 'https://def.example',
    'data:',
  ];
  const genericHosts = [
    "'self'", "'none'",
    'https://portal.example.com', 'https://cdn.example',
    'https://*.cdn.example', 'https://worker.example', 'https://child.example',
    'https://script.example', 'https://default.example', 'https://img.example',
    'https://api.example', 'https://fonts.example', 'https://plugins.example',
    'https://frame.example', 'https://ok.example', 'https://trusted-parent.example',
    'https://app.example.com:8443', 'https://intranet.example:8080',
    'https://portal.example.com:*', 'data:', 'blob:',
  ];

  const directivePoolFor = (name) => {
    if (name === 'script-src' || name === 'script-src-elem') return scriptSourcePool;
    if (name === 'style-src' || name === 'style-src-elem') return styleSourcePool;
    return genericHosts;
  };

  const headerCount = 2 + Math.floor(rng() * 3); // 2..4 headers
  const headers = [];
  let hasDuplicate = false;
  for (let h = 0; h < headerCount; h += 1) {
    const parts = [];
    // Each header declares a random rich subset of directives.
    const directiveNames = [
      'default-src', 'script-src', 'script-src-elem', 'style-src', 'style-src-elem',
      'worker-src', 'child-src', 'frame-src', 'img-src', 'connect-src',
      'font-src', 'object-src', 'base-uri', 'form-action', 'frame-ancestors',
    ];
    // Deterministic shuffle-ish selection via rng.
    const selected = directiveNames.filter(() => maybe(rng, 0.55));
    if (selected.length === 0) selected.push('default-src');
    // Occasionally inject a duplicate directive (first declaration must win).
    const duplicateTarget = maybe(rng, 0.35) ? pick(rng, selected) : null;

    for (const name of selected) {
      const pool = directivePoolFor(name);
      const count = 1 + Math.floor(rng() * 3);
      const sources = [];
      for (let i = 0; i < count; i += 1) {
        const tok = pick(rng, pool);
        if (!sources.includes(tok)) sources.push(tok);
      }
      if (sources.length === 0) sources.push("'self'");
      parts.push(`${name} ${sources.join(' ')}`);
      if (name === duplicateTarget) {
        // Duplicate declaration with a deliberately different (often broader)
        // list; the parser must keep the FIRST one.
        const dupSources = name.startsWith('script')
          ? ['https://evil-cdn.example', "'unsafe-inline'", '*']
          : ['https://duplicate-lookalike.example'];
        parts.push(`${name} ${dupSources.join(' ')}`);
        hasDuplicate = true;
      }
    }
    headers.push(parts.join('; '));
  }

  const hasWildcardSource = headers.some((h) => h.includes('*'));
  return {
    g, originSpec, origin, headers, groupNonce, content, h256, h384,
    hasDuplicate, hasWildcardSource,
  };
}

// Craft one adversarial-or-random request for group g and slot s.
function buildRequest(group, slot, globalIndex) {
  const rng = mulberry32(0x1234abcd ^ Math.imul(globalIndex + 1, 0x85ebca6b));
  const kind = REQUEST_KINDS[globalIndex % REQUEST_KINDS.length];
  const req = { id: `g${group.g}-r${slot}` , kind };

  const inlineCapable = kind === 'script' || kind === 'script-elem' ||
    kind === 'style' || kind === 'style-elem';
  const wantInline = inlineCapable && maybe(rng, 0.3);
  if (wantInline) {
    req.inline = true;
    const mode = rng();
    if (mode < 0.3) req.nonce = group.groupNonce; // matches a group nonce sometimes
    else if (mode < 0.5) req.nonce = 'wrong-nonce-value';
    if (maybe(rng, 0.6)) req.content = group.content;
    return req;
  }

  const bank = URL_BANK[kind] || URL_BANK.img;
  req.url = pick(rng, bank);

  if (kind === 'script' || kind === 'script-elem') {
    const flag = rng();
    if (flag < 0.2) {
      // Dynamic trust propagation case.
      req.parserInserted = false;
      req.createdByTrusted = true;
    } else if (flag < 0.35) {
      req.createdByTrusted = true; // parserInserted stays default true -> no propagation
    } else if (flag < 0.5) {
      req.nonce = group.groupNonce;
    } else if (flag < 0.62) {
      req.content = group.content;
    }
    if (maybe(rng, 0.12)) req.parserInserted = false;
  }
  return req;
}

function transcriptLine(result) {
  const b = result.blocked_by;
  return `${result.id}:${result.allowed ? 1 : 0}:${b ? b.policy_index + '>' + b.directive : '-'}`;
}

export function runBench() {
  const started = nowMs();
  const failures = [];
  const coverage = {
    kinds: new Set(),
    inline: 0,
    propagation: 0,
    wildcardSourceGroups: 0,
    duplicateGroups: 0,
    bareWildcardTargets: 0,
    subWildcardTargets: 0,
    pathLookalike: 0,
    explicitPortUrls: 0,
    hashRequests: 0,
    nonceRequests: 0,
  };

  const groups = [];
  for (let g = 0; g < BENCH_POLICY_GROUPS; g += 1) {
    groups.push(buildGroup(g));
  }

  const allResults = [];
  let allowed = 0;
  let blocked = 0;
  let globalIndex = 0;

  for (const group of groups) {
    const parsed = parsePolicies(group.headers);
    if (group.hasDuplicate) coverage.duplicateGroups += 1;
    if (group.hasWildcardSource) coverage.wildcardSourceGroups += 1;
    // Audit must always return a sorted unique tag array without throwing.
    const tags = auditPolicies(parsed);
    if (JSON.stringify(tags) !== JSON.stringify([...tags].sort())) {
      failures.push(`audit tags not sorted for group ${group.g}`);
    }

    for (let slot = 0; slot < REQUESTS_PER_GROUP; slot += 1) {
      const req = buildRequest(group, slot, globalIndex);
      coverage.kinds.add(req.kind);
      if (req.inline === true) coverage.inline += 1;
      if (req.parserInserted === false && req.createdByTrusted === true) {
        coverage.propagation += 1;
      }
      if (typeof req.content === 'string') coverage.hashRequests += 1;
      if (typeof req.nonce === 'string') coverage.nonceRequests += 1;
      if (typeof req.url === 'string') {
        const u = parseAbsoluteUrl(req.url);
        if (u) {
          if (u.host === 'cdn.example') coverage.bareWildcardTargets += 1;
          if (u.host && u.host.endsWith('.cdn.example')) coverage.subWildcardTargets += 1;
          if (u.portExplicit) coverage.explicitPortUrls += 1;
          const p = u.path || '';
          if (p.includes('static2') || p.endsWith('/static') || p.includes('a.js.bak')) {
            coverage.pathLookalike += 1;
          }
        }
      }

      const result = evaluateRequest(parsed, req, group.origin);
      allResults.push(result);
      if (result.allowed) allowed += 1; else blocked += 1;

      // Intersection / blocked_by consistency against per-policy decisions.
      const individuals = parsed.map((p) => adjudicatePolicy(p, req, group.origin));
      const everyAllow = individuals.every((d) => d.allow);
      if (result.allowed !== everyAllow) {
        failures.push(`intersection mismatch ${req.id}: result=${result.allowed} every=${everyAllow}`);
      }
      if (!result.allowed) {
        const firstDeny = individuals.findIndex((d) => !d.allow);
        if (firstDeny < 0) {
          failures.push(`blocked result but no denying policy ${req.id}`);
        } else {
          const expected = individuals[firstDeny];
          const b = result.blocked_by;
          if (!b || b.policy_index !== firstDeny || b.directive !== expected.directive) {
            failures.push(
              `blocked_by mismatch ${req.id}: got ${JSON.stringify(b)} ` +
              `expected {policy_index:${firstDeny},directive:${expected.directive}}`,
            );
          }
        }
      }
      globalIndex += 1;
    }
  }

  // Determinism pass: re-evaluate every request from the same fixtures.
  const secondTranscript = [];
  let idx = 0;
  for (const group of groups) {
    const parsed = parsePolicies(group.headers);
    for (let slot = 0; slot < REQUESTS_PER_GROUP; slot += 1) {
      const req = buildRequest(group, slot, idx);
      const again = evaluateRequest(parsed, req, group.origin);
      if (JSON.stringify(again) !== JSON.stringify(allResults[idx])) {
        failures.push(`nondeterministic decision at ${allResults[idx].id}`);
      }
      secondTranscript.push(transcriptLine(again));
      idx += 1;
    }
  }

  const transcript = allResults.map(transcriptLine).join('\n');
  const checksum = checksum16(transcript);
  const checksumSecond = checksum16(secondTranscript.join('\n'));
  if (checksum !== checksumSecond) failures.push('transcript checksum mismatch across passes');
  if (!/^[0-9a-f]{16}$/.test(checksum)) failures.push('bad checksum format');

  // Fixed spec conformance suite.
  const curated = runCuratedChecks();
  if (!curated.ok) {
    for (const f of curated.failures) failures.push(`curated ${f.name}: ${f.error}`);
  }

  // Coverage floors prove the adversarial surface was actually exercised.
  const coverageKindCount = coverage.kinds.size;
  if (coverageKindCount !== REQUEST_KINDS.length) {
    failures.push(`kind coverage ${coverageKindCount}/${REQUEST_KINDS.length}`);
  }
  if (coverage.inline < 200) failures.push(`inline coverage too low: ${coverage.inline}`);
  if (coverage.propagation < 40) failures.push(`trust propagation coverage low: ${coverage.propagation}`);
  if (coverage.wildcardSourceGroups < 100) failures.push(`wildcard-policy groups low: ${coverage.wildcardSourceGroups}`);
  if (coverage.bareWildcardTargets < 80) failures.push(`bare wildcard target coverage low: ${coverage.bareWildcardTargets}`);
  if (coverage.subWildcardTargets < 30) failures.push(`subdomain wildcard target coverage low: ${coverage.subWildcardTargets}`);
  if (coverage.pathLookalike < 60) failures.push(`path lookalike coverage low: ${coverage.pathLookalike}`);
  if (coverage.explicitPortUrls < 25) failures.push(`explicit port coverage low: ${coverage.explicitPortUrls}`);
  if (coverage.duplicateGroups < 100) failures.push(`duplicate-policy groups low: ${coverage.duplicateGroups}`);

  const seconds = (nowMs() - started) / 1000;
  const invariantsOk = failures.length === 0 && curated.ok;

  return {
    op: 'bench',
    ok: invariantsOk,
    policies: BENCH_POLICY_GROUPS,
    decisions: allResults.length,
    allowed,
    blocked,
    invariants_ok: invariantsOk,
    checksum,
    seconds: Number(seconds.toFixed(6)),
    peak_rss_bytes: rssBytes(),
    // Diagnostic detail (not part of the documented CLI schema).
    _diagnostics: {
      failures,
      curated_passed: `${curated.passed}/${curated.total}`,
      coverage: { ...coverage, kinds: coverageKindCount },
    },
  };
}

// Documented CLI JSON projection (exact README field set/order).
export function benchCliJson(bench) {
  return {
    op: 'bench',
    ok: bench.ok,
    policies: bench.policies,
    decisions: bench.decisions,
    allowed: bench.allowed,
    blocked: bench.blocked,
    invariants_ok: bench.invariants_ok,
    checksum: bench.checksum,
    seconds: bench.seconds,
    peak_rss_bytes: bench.peak_rss_bytes,
  };
}
