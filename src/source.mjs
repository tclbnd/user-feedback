// CSP source-expression parsing and resource matching.
// Implements README section 4 exactly: 'none' / 'self', scheme sources,
// host sources with leading '*.', bare '*', optional port / :*, and
// directory-prefix vs exact path matching.

import { sha256Base64, sha384Base64 } from './sha.mjs';
import { defaultPortForScheme, effectivePort } from './url.mjs';

export function parseSourceToken(token) {
  if (typeof token !== 'string') return { kind: 'invalid', raw: token };

  // Quoted keyword / expression forms.
  if (token.length >= 2 && token.charAt(0) === "'" && token.charAt(token.length - 1) === "'") {
    const inner = token.slice(1, -1);
    if (inner === 'none') return { kind: 'none', raw: token };
    if (inner === 'self') return { kind: 'self', raw: token };
    if (inner === 'unsafe-inline') return { kind: 'keyword', name: 'unsafe-inline', raw: token };
    if (inner === 'unsafe-eval') return { kind: 'keyword', name: 'unsafe-eval', raw: token };
    if (inner === 'strict-dynamic') return { kind: 'keyword', name: 'strict-dynamic', raw: token };
    if (inner === 'unsafe-hashes') return { kind: 'keyword', name: 'unsafe-hashes', raw: token };
    if (inner === 'report-sample') return { kind: 'keyword', name: 'report-sample', raw: token };
    if (inner.startsWith('nonce-')) {
      return { kind: 'nonce', value: inner.slice('nonce-'.length), raw: token };
    }
    if (inner.startsWith('sha256-')) {
      return { kind: 'hash', alg: 'sha256', value: inner.slice('sha256-'.length), raw: token };
    }
    if (inner.startsWith('sha384-')) {
      return { kind: 'hash', alg: 'sha384', value: inner.slice('sha384-'.length), raw: token };
    }
    if (inner.startsWith('sha512-')) {
      return { kind: 'hash', alg: 'sha512', value: inner.slice('sha512-'.length), raw: token };
    }
    return { kind: 'keyword', name: inner.toLowerCase(), raw: token };
  }

  // Bare scheme source: `https:`, `data:`, `blob:`, ...
  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):$/.exec(token);
  if (schemeMatch) {
    return { kind: 'scheme', scheme: schemeMatch[1].toLowerCase(), raw: token };
  }

  return parseHostSource(token);
}

function parseHostSource(token) {
  let explicitScheme = null;
  let rest = token;
  const schemeUrl = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/([\s\S]+)$/.exec(token);
  if (schemeUrl) {
    explicitScheme = schemeUrl[1].toLowerCase();
    rest = schemeUrl[2];
  }

  let path = null;
  const slash = rest.indexOf('/');
  let hostPort;
  if (slash >= 0) {
    hostPort = rest.slice(0, slash);
    path = rest.slice(slash);
  } else {
    hostPort = rest;
  }

  let hostRaw = '';
  let portRaw = null;
  if (hostPort.startsWith('[')) {
    const close = hostPort.indexOf(']');
    if (close < 0) return { kind: 'invalid', raw: token };
    hostRaw = hostPort.slice(1, close).toLowerCase();
    const tail = hostPort.slice(close + 1);
    if (tail.startsWith(':')) portRaw = tail.slice(1);
    else if (tail !== '') return { kind: 'invalid', raw: token };
  } else {
    const colon = hostPort.indexOf(':');
    if (colon >= 0) {
      hostRaw = hostPort.slice(0, colon).toLowerCase();
      portRaw = hostPort.slice(colon + 1);
    } else {
      hostRaw = hostPort.toLowerCase();
    }
  }

  let wild = 'none'; // 'none' | 'any' ('*') | 'suffix' ('*.example.com')
  let hostBase = hostRaw;
  if (hostRaw === '*') {
    wild = 'any';
    hostBase = '*';
  } else if (hostRaw.startsWith('*.')) {
    wild = 'suffix';
    hostBase = hostRaw.slice(2);
  }

  let portMode = 'default'; // 'default' | 'any' | 'exact' | 'invalid'
  let portValue = null;
  if (portRaw === '*') {
    portMode = 'any';
  } else if (portRaw !== null && portRaw !== '') {
    if (/^\d+$/.test(portRaw)) {
      const n = Number(portRaw);
      if (n >= 1 && n <= 65535) {
        portMode = 'exact';
        portValue = n;
      } else {
        portMode = 'invalid';
      }
    } else {
      portMode = 'invalid';
    }
  }

  return {
    kind: 'host',
    explicitScheme,
    host: hostBase,
    wild,
    portMode,
    portValue,
    path,
    raw: token,
  };
}

function matchesSelf(reqUrl, origin) {
  if (!reqUrl || !origin) return false;
  if (reqUrl.scheme !== origin.scheme) return false;
  if (reqUrl.host !== origin.host) return false;
  return effectivePort(reqUrl) === origin.port;
}

function matchesHostSource(desc, reqUrl, origin) {
  if (!reqUrl || desc.kind !== 'host') return false;

  // Scheme constraint.
  if (desc.explicitScheme !== null) {
    if (reqUrl.scheme !== desc.explicitScheme) return false;
  } else if (origin) {
    // Scheme-less host source: same protocol as the document origin, except an
    // http document may load https resources (explicit upgrade allowance).
    if (reqUrl.scheme !== origin.scheme &&
        !(origin.scheme === 'http' && reqUrl.scheme === 'https')) {
      return false;
    }
  }

  // Host constraint. Wildcard suffix must never match the bare registrable
  // domain; the bare '*' matches every host.
  if (desc.wild === 'any') {
    if (reqUrl.host === '') return false;
  } else if (desc.wild === 'suffix') {
    const base = desc.host;
    if (base === '' || reqUrl.host === '' ) return false;
    if (reqUrl.host === base) return false; // explicit: no bare-domain match
    if (!reqUrl.host.endsWith('.' + base)) return false;
  } else if (reqUrl.host !== desc.host) {
    return false;
  }

  // Port constraint. An omitted port means the protocol default port; ': *'
  // accepts any effective port.
  const reqPort = effectivePort(reqUrl);
  if (desc.portMode === 'exact') {
    if (reqPort !== desc.portValue) return false;
  } else if (desc.portMode === 'any') {
    // any port
  } else if (desc.portMode === 'default') {
    const def = defaultPortForScheme(reqUrl.scheme);
    if (def === null || reqPort !== def) return false;
  } else {
    return false; // malformed port expression
  }

  // Path constraint: trailing '/' => directory prefix; otherwise exact.
  if (desc.path !== null) {
    const reqPath = reqUrl.path || '/';
    if (desc.path.endsWith('/')) {
      if (!reqPath.startsWith(desc.path)) return false;
    } else if (reqPath !== desc.path) {
      return false;
    }
  }
  return true;
}

// Match a resource URL against a raw source-expression list.
export function sourceListAllows(sources, reqUrl, origin) {
  if (!Array.isArray(sources) || sources.length === 0) return false;
  for (const token of sources) {
    const desc = parseSourceToken(token);
    if (desc.kind === 'none') {
      // A sole 'none' (or a list with no other matchable expression) denies.
      if (sources.length === 1) return false;
      continue;
    }
    if (desc.kind === 'self') {
      if (matchesSelf(reqUrl, origin)) return true;
      continue;
    }
    if (desc.kind === 'scheme') {
      if (reqUrl && reqUrl.scheme === desc.scheme) return true;
      continue;
    }
    if (desc.kind === 'host') {
      if (matchesHostSource(desc, reqUrl, origin)) return true;
      continue;
    }
    // nonce / hash / keyword expressions never match a URL directly.
  }
  return false;
}

export function listContainsStrictDynamic(sources) {
  return Array.isArray(sources) && sources.some((t) => {
    const d = parseSourceToken(t);
    return d.kind === 'keyword' && d.name === 'strict-dynamic';
  });
}

export function listHasTrustMarker(sources) {
  return Array.isArray(sources) && sources.some((t) => {
    const d = parseSourceToken(t);
    return d.kind === 'nonce' ||
      d.kind === 'hash' ||
      (d.kind === 'keyword' && d.name === 'strict-dynamic');
  });
}

export function listContainsUnsafeInline(sources) {
  return Array.isArray(sources) && sources.some((t) => {
    const d = parseSourceToken(t);
    return d.kind === 'keyword' && d.name === 'unsafe-inline';
  });
}

export function nonceMatchesSourceList(sources, nonce) {
  if (typeof nonce !== 'string' || nonce.length === 0) return false;
  return Array.isArray(sources) && sources.some((t) => {
    const d = parseSourceToken(t);
    return d.kind === 'nonce' && d.value === nonce;
  });
}

export function hashMatchesContent(sources, content) {
  if (typeof content !== 'string' || !Array.isArray(sources)) return false;
  for (const token of sources) {
    const d = parseSourceToken(token);
    if (d.kind !== 'hash') continue;
    let digest = null;
    if (d.alg === 'sha256') digest = sha256Base64(content);
    else if (d.alg === 'sha384') digest = sha384Base64(content);
    else continue; // sha512 not part of the documented rule set
    if (digest === d.value) return true;
  }
  return false;
}

// Audit helper: does the list contain an over-broad script host / scheme source
// while strict-dynamic is NOT enabled in that same effective list?
export function findOverBroadScriptSource(sources) {
  if (!Array.isArray(sources)) return null;
  if (listContainsStrictDynamic(sources)) return null;
  for (const token of sources) {
    const d = parseSourceToken(token);
    if (d.kind === 'host' && (d.wild === 'any' || d.wild === 'suffix')) {
      return { token, reason: 'wildcard-host' };
    }
    if (d.kind === 'scheme' && (d.scheme === 'http' || d.scheme === 'https' || d.scheme === 'data')) {
      return { token, reason: 'broad-scheme' };
    }
  }
  return null;
}
