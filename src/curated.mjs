// Fixed adversarial conformance suite. Every case maps to a rule or a historical
// bypass called out in the task/README. runCuratedChecks() returns a structured
// failure list so the benchmark can expose "zero decision deviation".

import { parseDocumentOrigin } from './url.mjs';
import { parsePolicies } from './policy.mjs';
import { evaluateRequest } from './evaluate.mjs';
import { auditPolicies } from './audit.mjs';
import { sha256Base64, sha384Base64, checksum16 } from './sha.mjs';

const ORIGIN = parseDocumentOrigin('https://portal.example.com');
const HTTP_ORIGIN = parseDocumentOrigin('http://legacy.example.com');

function decide(headers, req, origin = ORIGIN) {
  return evaluateRequest(parsePolicies(headers), req, origin);
}

function isBlocked(result, policyIndex, directive) {
  if (result.allowed) return 'expected block but allowed: ' + JSON.stringify(result);
  const b = result.blocked_by;
  if (!b) return 'blocked but blocked_by is null';
  if (b.policy_index !== policyIndex) {
    return `policy_index expected ${policyIndex} got ${b.policy_index}`;
  }
  if (directive !== undefined && b.directive !== directive) {
    return `directive expected ${directive} got ${b.directive}`;
  }
  return null;
}

function isAllowed(result) {
  return result.allowed ? null : 'expected allow but blocked: ' + JSON.stringify(result.blocked_by);
}

const CASES = [
  {
    name: 'duplicate-directive-first-declaration-wins',
    run() {
      const h = ["script-src 'self' https://first-cdn.example; script-src https://evil-cdn.example"];
      let e = isBlocked(decide(h, { id: 'd1', kind: 'script', url: 'https://evil-cdn.example/x.js' }), 0, 'script-src');
      if (e) return e;
      e = isAllowed(decide(h, { id: 'd2', kind: 'script', url: 'https://first-cdn.example/a.js' }));
      if (e) return e;
      e = isAllowed(decide(h, { id: 'd3', kind: 'script', url: 'https://portal.example.com/a.js' }));
      if (e) return e;
      // Case-insensitive directive name, repeated with different casing.
      const h2 = ['Script-Src \'self\'; SCRIPT-SRC https://evil-cdn.example'];
      return isBlocked(decide(h2, { id: 'd4', kind: 'script', url: 'https://evil-cdn.example/x.js' }), 0, 'script-src');
    },
  },
  {
    name: 'multi-policy-intersection-records-first-rejecting-policy',
    run() {
      const h = ['script-src https://a.example', 'script-src https://b.example'];
      // url matches policy 1's host but not policy 0's -> first reject is index 0.
      let e = isBlocked(decide(h, { id: 'm1', kind: 'script', url: 'https://b.example/x.js' }), 0, 'script-src');
      if (e) return e;
      // url matches policy 0's host but not policy 1's -> first reject index 1.
      e = isBlocked(decide(h, { id: 'm2', kind: 'script', url: 'https://a.example/x.js' }), 1, 'script-src');
      if (e) return e;
      // url matching both -> allowed.
      const hBoth = ['script-src https://a.example', 'script-src https://a.example'];
      e = isAllowed(decide(hBoth, { id: 'm3', kind: 'script', url: 'https://a.example/x.js' }));
      if (e) return e;
      // A later strict 'none' policy is irrelevant when an earlier one rejects.
      const h3 = ['script-src https://a.example', 'script-src https://b.example', "script-src 'none'"];
      return isBlocked(decide(h3, { id: 'm4', kind: 'script', url: 'https://b.example/z.js' }), 0, 'script-src');
    },
  },
  {
    name: 'wildcard-subdomain-never-matches-bare-domain',
    run() {
      const h = ['script-src https://*.cdn.example'];
      let e = isBlocked(decide(h, { id: 'w1', kind: 'script', url: 'https://cdn.example/x.js' }), 0, 'script-src');
      if (e) return e;
      e = isAllowed(decide(h, { id: 'w2', kind: 'script', url: 'https://a.cdn.example/x.js' }));
      if (e) return e;
      e = isAllowed(decide(h, { id: 'w3', kind: 'script', url: 'https://x.y.cdn.example/z.js' }));
      if (e) return e;
      e = isBlocked(decide(h, { id: 'w4', kind: 'script', url: 'https://cdn.example.evil.com/x.js' }), 0, 'script-src');
      if (e) return e;
      const star = ['script-src *'];
      return isAllowed(decide(star, { id: 'w5', kind: 'script', url: 'https://any-host.example/x.js' }));
    },
  },
  {
    name: 'path-prefix-boundary-and-exact-path',
    run() {
      const prefix = ['script-src https://cdn.example/static/'];
      let e = isAllowed(decide(prefix, { id: 'p1', kind: 'script', url: 'https://cdn.example/static/app.js' }));
      if (e) return e;
      e = isAllowed(decide(prefix, { id: 'p2', kind: 'script', url: 'https://cdn.example/static/' }));
      if (e) return e;
      e = isBlocked(decide(prefix, { id: 'p3', kind: 'script', url: 'https://cdn.example/static2/app.js' }), 0, 'script-src');
      if (e) return e;
      e = isBlocked(decide(prefix, { id: 'p4', kind: 'script', url: 'https://cdn.example/static' }), 0, 'script-src');
      if (e) return e;
      const exact = ['script-src https://cdn.example/js/a.js'];
      e = isAllowed(decide(exact, { id: 'p5', kind: 'script', url: 'https://cdn.example/js/a.js' }));
      if (e) return e;
      e = isAllowed(decide(exact, { id: 'p6', kind: 'script', url: 'https://cdn.example/js/a.js?token=1' }));
      if (e) return e;
      e = isBlocked(decide(exact, { id: 'p7', kind: 'script', url: 'https://cdn.example/js/a.js.bak' }), 0, 'script-src');
      if (e) return e;
      return isBlocked(decide(exact, { id: 'p8', kind: 'script', url: 'https://cdn.example/js/b.js' }), 0, 'script-src');
    },
  },
  {
    name: 'default-ports-explicit-ports-and-port-wildcard',
    run() {
      const noPort = ['script-src https://portal.example.com'];
      let e = isAllowed(decide(noPort, { id: 'port1', kind: 'script', url: 'https://portal.example.com/a.js' }));
      if (e) return e;
      e = isAllowed(decide(noPort, { id: 'port2', kind: 'script', url: 'https://portal.example.com:443/a.js' }));
      if (e) return e;
      e = isBlocked(decide(noPort, { id: 'port3', kind: 'script', url: 'https://portal.example.com:8443/a.js' }), 0, 'script-src');
      if (e) return e;
      const exactPort = ['script-src https://portal.example.com:8443'];
      e = isAllowed(decide(exactPort, { id: 'port4', kind: 'script', url: 'https://portal.example.com:8443/a.js' }));
      if (e) return e;
      e = isBlocked(decide(exactPort, { id: 'port5', kind: 'script', url: 'https://portal.example.com/a.js' }), 0, 'script-src');
      if (e) return e;
      const anyPort = ['script-src https://portal.example.com:*'];
      e = isAllowed(decide(anyPort, { id: 'port6', kind: 'script', url: 'https://portal.example.com:8443/a.js' }));
      if (e) return e;
      e = isAllowed(decide(anyPort, { id: 'port7', kind: 'script', url: 'https://portal.example.com:9999/a.js' }));
      if (e) return e;
      // Scheme-less source on an http origin allows same http and https upgrade.
      const schemeLess = ['script-src legacy.example.com'];
      e = isAllowed(decide(schemeLess, { id: 'port8', kind: 'script', url: 'http://legacy.example.com/a.js' }, HTTP_ORIGIN));
      if (e) return e;
      e = isAllowed(decide(schemeLess, { id: 'port9', kind: 'script', url: 'https://legacy.example.com/a.js' }, HTTP_ORIGIN));
      if (e) return e;
      e = isBlocked(decide(schemeLess, { id: 'port10', kind: 'script', url: 'http://portal.example.com/a.js' }, ORIGIN), 0, 'script-src');
      if (e) return e;
      // 'self' is exact origin triple equality (no upgrade allowance).
      const self = ["script-src 'self'"];
      e = isAllowed(decide(self, { id: 'port11', kind: 'script', url: 'https://portal.example.com:443/a.js' }));
      if (e) return e;
      return isBlocked(decide(self, { id: 'port12', kind: 'script', url: 'https://portal.example.com:8443/a.js' }), 0, 'script-src');
    },
  },
  {
    name: 'nonce-and-hash-invalidate-bare-unsafe-inline',
    run() {
      const withNonce = ["script-src 'nonce-n1' 'unsafe-inline'"];
      let e = isBlocked(decide(withNonce, { id: 'n1', kind: 'script', inline: true }), 0, 'script-src');
      if (e) return e;
      e = isAllowed(decide(withNonce, { id: 'n2', kind: 'script', inline: true, nonce: 'n1' }));
      if (e) return e;
      e = isBlocked(decide(withNonce, { id: 'n3', kind: 'script', inline: true, nonce: 'n2' }), 0, 'script-src');
      if (e) return e;
      const bare = ["script-src 'unsafe-inline'"];
      e = isAllowed(decide(bare, { id: 'n4', kind: 'script', inline: true }));
      if (e) return e;
      const content = 'console.log("hi")';
      const h256 = sha256Base64(content);
      const h384 = sha384Base64(content);
      const hashPolicy = [`script-src 'sha256-${h256}' 'unsafe-inline'`];
      e = isAllowed(decide(hashPolicy, { id: 'h1', kind: 'script', inline: true, content }));
      if (e) return e;
      e = isBlocked(decide(hashPolicy, { id: 'h2', kind: 'script', inline: true, content: 'different' }), 0, 'script-src');
      if (e) return e;
      e = isBlocked(decide(hashPolicy, { id: 'h3', kind: 'script', inline: true }), 0, 'script-src');
      if (e) return e;
      const hash384 = [`script-src 'sha384-${h384}'`];
      e = isAllowed(decide(hash384, { id: 'h4', kind: 'script', inline: true, content }));
      if (e) return e;
      // Inline style follows the same trust-marker rule.
      const stylePolicy = ["style-src 'nonce-s1' 'unsafe-inline'"];
      e = isAllowed(decide(stylePolicy, { id: 's1', kind: 'style-elem', inline: true, nonce: 's1' }));
      if (e) return e;
      return isBlocked(decide(stylePolicy, { id: 's2', kind: 'style-elem', inline: true }), 0, 'style-src');
    },
  },
  {
    name: 'strict-dynamic-ignores-hosts-and-propagates-only-trusted',
    run() {
      const sd = ["script-src 'strict-dynamic' https://whitelist.example 'self'"];
      let e = isBlocked(
        decide(sd, { id: 'sd1', kind: 'script-elem', url: 'https://whitelist.example/a.js' }),
        0, 'script-src',
      );
      if (e) return e;
      e = isAllowed(decide(sd, {
        id: 'sd2', kind: 'script-elem', url: 'https://whitelist.example/a.js',
        parserInserted: false, createdByTrusted: true,
      }));
      if (e) return e;
      // parserInserted defaults to true -> propagation must not apply even if
      // createdByTrusted is set.
      e = isBlocked(decide(sd, {
        id: 'sd3', kind: 'script', url: 'https://whitelist.example/a.js',
        createdByTrusted: true,
      }), 0, 'script-src');
      if (e) return e;
      // A nonce attribute not present in the policy never helps.
      e = isBlocked(decide(sd, { id: 'sd4', kind: 'script', url: 'https://whitelist.example/a.js', nonce: 'nope' }), 0, 'script-src');
      if (e) return e;
      const sdNonce = ["script-src 'strict-dynamic' 'nonce-sd1' https://whitelist.example"];
      e = isAllowed(decide(sdNonce, { id: 'sd5', kind: 'script', url: 'https://whitelist.example/a.js', nonce: 'sd1' }));
      if (e) return e;
      const content = 'var trusted=1';
      const sdHash = [`script-src 'strict-dynamic' 'sha256-${sha256Base64(content)}'`];
      e = isAllowed(decide(sdHash, { id: 'sd6', kind: 'script', url: 'https://x.example/a.js', content }));
      if (e) return e;
      // strict-dynamic also voids unsafe-inline for inline requests.
      const sdInline = ["script-src 'strict-dynamic' 'unsafe-inline'"];
      e = isBlocked(decide(sdInline, { id: 'sd7', kind: 'script', inline: true }), 0, 'script-src');
      if (e) return e;
      const sdInlineNonce = ["script-src 'strict-dynamic' 'nonce-z' 'unsafe-inline'"];
      return isAllowed(decide(sdInlineNonce, { id: 'sd8', kind: 'script', inline: true, nonce: 'z' }));
    },
  },
  {
    name: 'worker-fallback-chain-order',
    run() {
      const full = ['worker-src https://worker.example; child-src https://child.example; script-src https://script.example; default-src https://default.example'];
      let e = isAllowed(decide(full, { id: 'wk1', kind: 'worker', url: 'https://worker.example/w.js' }));
      if (e) return e;
      e = isBlocked(decide(full, { id: 'wk2', kind: 'worker', url: 'https://other.example/w.js' }), 0, 'worker-src');
      if (e) return e;
      const child = ['child-src https://child.example; script-src https://script.example; default-src https://default.example'];
      e = isAllowed(decide(child, { id: 'wk3', kind: 'worker', url: 'https://child.example/w.js' }));
      if (e) return e;
      const script = ['script-src https://script.example; default-src https://default.example'];
      e = isAllowed(decide(script, { id: 'wk4', kind: 'worker', url: 'https://script.example/w.js' }));
      if (e) return e;
      const def = ['default-src https://default.example'];
      e = isAllowed(decide(def, { id: 'wk5', kind: 'worker', url: 'https://default.example/w.js' }));
      if (e) return e;
      e = isBlocked(decide(def, { id: 'wk6', kind: 'worker', url: 'https://other.example/w.js' }), 0, 'default-src');
      if (e) return e;
      // A declared worker-src ('none') must stop the chain at worker-src.
      const stop = ["worker-src 'none'; child-src https://child.example"];
      return isBlocked(decide(stop, { id: 'wk7', kind: 'worker', url: 'https://child.example/w.js' }), 0, 'worker-src');
    },
  },
  {
    name: 'style-element-and-frame-fallback-chains',
    run() {
      const styleFull = ['style-src-elem https://elem.example; style-src https://style.example; default-src https://def.example'];
      let e = isAllowed(decide(styleFull, { id: 'st1', kind: 'style-elem', url: 'https://elem.example/s.css' }));
      if (e) return e;
      e = isBlocked(decide(styleFull, { id: 'st2', kind: 'style-elem', url: 'https://style.example/s.css' }), 0, 'style-src-elem');
      if (e) return e;
      const styleFallback = ['style-src https://style.example; default-src https://def.example'];
      e = isAllowed(decide(styleFallback, { id: 'st3', kind: 'style-elem', url: 'https://style.example/s.css' }));
      if (e) return e;
      const styleDefault = ['default-src https://def.example'];
      e = isAllowed(decide(styleDefault, { id: 'st4', kind: 'style', url: 'https://def.example/s.css' }));
      if (e) return e;
      const frameFull = ['frame-src https://frame.example; child-src https://child.example; default-src https://def.example'];
      e = isAllowed(decide(frameFull, { id: 'fr1', kind: 'frame', url: 'https://frame.example/f' }));
      if (e) return e;
      e = isBlocked(decide(frameFull, { id: 'fr2', kind: 'frame', url: 'https://child.example/f' }), 0, 'frame-src');
      const frameChild = ['child-src https://child.example'];
      return isAllowed(decide(frameChild, { id: 'fr3', kind: 'frame', url: 'https://child.example/f' }));
    },
  },
  {
    name: 'non-fetch-directives-never-fall-back-to-default',
    run() {
      // default-src 'none' must NOT restrict base-uri / form-action /
      // frame-ancestors when their own directive is undeclared.
      const defNone = ["default-src 'none'"];
      let e = isAllowed(decide(defNone, { id: 'nf1', kind: 'base-uri', url: 'https://evil.example/base' }));
      if (e) return e;
      e = isAllowed(decide(defNone, { id: 'nf2', kind: 'form-action', url: 'https://evil.example/submit' }));
      if (e) return e;
      e = isAllowed(decide(defNone, { id: 'nf3', kind: 'frame-ancestors', url: 'https://evil.example/parent' }));
      if (e) return e;
      // Declared own directive is enforced strictly.
      e = isBlocked(decide(['base-uri \'none\''], { id: 'nf4', kind: 'base-uri', url: 'https://evil.example/base' }), 0, 'base-uri');
      if (e) return e;
      e = isAllowed(decide(['base-uri https://ok.example'], { id: 'nf5', kind: 'base-uri', url: 'https://ok.example/base' }));
      if (e) return e;
      // form-action 'self' does not inherit a permissive default-src host.
      const fa = ["form-action 'self'; default-src https://default.example"];
      e = isAllowed(decide(fa, { id: 'nf6', kind: 'form-action', url: 'https://portal.example.com/form' }));
      if (e) return e;
      e = isBlocked(decide(fa, { id: 'nf7', kind: 'form-action', url: 'https://default.example/submit' }), 0, 'form-action');
      if (e) return e;
      return isBlocked(decide(["frame-ancestors 'none'"], { id: 'nf8', kind: 'frame-ancestors', url: 'https://portal.example.com/' }), 0, 'frame-ancestors');
    },
  },
  {
    name: 'none-scheme-and-other-resource-kinds',
    run() {
      let e = isBlocked(decide(["default-src 'none'"], { id: 'o1', kind: 'img', url: 'https://x.example/y.png' }), 0, 'default-src');
      if (e) return e;
      e = isBlocked(decide(["img-src 'none'"], { id: 'o2', kind: 'img', url: 'https://x.example/y.png' }), 0, 'img-src');
      if (e) return e;
      // 'none' alongside a matchable host is not a sole-none denial.
      e = isAllowed(decide(["img-src 'none' https://img.example"], { id: 'o3', kind: 'img', url: 'https://img.example/a.png' }));
      if (e) return e;
      e = isAllowed(decide(['script-src data:'], { id: 'o4', kind: 'script', url: 'data:text/javascript,alert(1)' }));
      if (e) return e;
      e = isAllowed(decide(['img-src data:'], { id: 'o5', kind: 'img', url: 'data:image/png;base64,iVBOR' }));
      if (e) return e;
      e = isAllowed(decide(['connect-src blob:'], { id: 'o6', kind: 'connect', url: 'blob:https://portal.example.com/uuid' }));
      if (e) return e;
      e = isAllowed(decide(['connect-src https://api.example'], { id: 'o7', kind: 'connect', url: 'https://api.example/v1' }));
      if (e) return e;
      e = isAllowed(decide(['font-src https://fonts.example'], { id: 'o8', kind: 'font', url: 'https://fonts.example/f.woff2' }));
      if (e) return e;
      return isAllowed(decide(['object-src https://plugins.example'], { id: 'o9', kind: 'object', url: 'https://plugins.example/p.swf' }));
    },
  },
  {
    name: 'audit-tags-exact-sets-and-order',
    run() {
      const audit = (headers) => auditPolicies(parsePolicies(headers));
      let got = audit(["default-src 'none'", "base-uri 'self'"]);
      if (JSON.stringify(got) !== '[]') return 'case A expected [] got ' + JSON.stringify(got);
      got = audit(["script-src 'unsafe-inline'"]);
      if (JSON.stringify(got) !== JSON.stringify(['MISSING_BASE_URI', 'MISSING_OBJECT_SRC', 'UNSAFE_INLINE_SCRIPT'])) {
        return 'case B got ' + JSON.stringify(got);
      }
      got = audit(["script-src 'strict-dynamic' https://*.x.example"]);
      if (JSON.stringify(got) !== JSON.stringify(['MISSING_BASE_URI', 'MISSING_OBJECT_SRC'])) {
        return 'case C got ' + JSON.stringify(got);
      }
      got = audit(['script-src https://*.x.example']);
      if (JSON.stringify(got) !== JSON.stringify(['MISSING_BASE_URI', 'MISSING_OBJECT_SRC', 'WILDCARD_SCRIPT_HOST'])) {
        return 'case D got ' + JSON.stringify(got);
      }
      got = audit(["object-src 'none'; base-uri 'none'; script-src 'nonce-a' 'unsafe-inline'"]);
      if (JSON.stringify(got) !== '[]') return 'case E got ' + JSON.stringify(got);
      // The ignored duplicate 'unsafe-inline' must not produce a tag.
      got = audit(["script-src 'nonce-a'; script-src 'unsafe-inline'"]);
      if (JSON.stringify(got) !== JSON.stringify(['MISSING_BASE_URI', 'MISSING_OBJECT_SRC'])) {
        return 'case F got ' + JSON.stringify(got);
      }
      got = audit(["default-src 'unsafe-inline'"]);
      if (!got.includes('UNSAFE_INLINE_SCRIPT')) return 'case G got ' + JSON.stringify(got);
      got = audit(['script-src http:']);
      if (!got.includes('WILDCARD_SCRIPT_HOST')) return 'case H1 got ' + JSON.stringify(got);
      got = audit(['script-src data:']);
      if (!got.includes('WILDCARD_SCRIPT_HOST')) return 'case H2 got ' + JSON.stringify(got);
      got = audit(['script-src *']);
      if (!got.includes('WILDCARD_SCRIPT_HOST')) return 'case H3 got ' + JSON.stringify(got);
      got = audit(['script-src https://specific.example']);
      if (got.includes('WILDCARD_SCRIPT_HOST')) return 'case H4 got ' + JSON.stringify(got);
      got = audit(["object-src 'none'", "base-uri 'none'", "script-src 'unsafe-inline'", 'script-src https://*.evil.example']);
      if (JSON.stringify(got) !== JSON.stringify(['UNSAFE_INLINE_SCRIPT', 'WILDCARD_SCRIPT_HOST'])) {
        return 'case I got ' + JSON.stringify(got);
      }
      return null;
    },
  },
  {
    name: 'checksum-is-16-hex-and-deterministic',
    run() {
      const a = checksum16('hello-transcript');
      const b = checksum16('hello-transcript');
      if (a !== b) return 'checksum not deterministic';
      if (!/^[0-9a-f]{16}$/.test(a)) return 'bad checksum format: ' + a;
      if (checksum16('other') === a) return 'checksum collided for different input';
      return null;
    },
  },
];

export function runCuratedChecks() {
  const failures = [];
  let passed = 0;
  for (const c of CASES) {
    let err = null;
    try {
      err = c.run();
    } catch (ex) {
      err = 'threw ' + (ex && ex.message ? ex.message : String(ex));
    }
    if (err) failures.push({ name: c.name, error: err });
    else passed += 1;
  }
  return { ok: failures.length === 0, passed, total: CASES.length, failures };
}

export const CURATED_CASE_NAMES = CASES.map((c) => c.name);
