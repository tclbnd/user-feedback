// Minimal, deterministic URL / origin parser for the CSP kernel.
// Deliberately avoids the global URL so the adjudication core behaves
// identically under Node and other ES runtimes.

export function defaultPortForScheme(scheme) {
  if (scheme === 'http') return 80;
  if (scheme === 'https') return 443;
  if (scheme === 'ws') return 80;
  if (scheme === 'wss') return 443;
  return null;
}

function splitFragmentQuery(rest) {
  let hash = '';
  let query = '';
  let body = rest;
  const hashIdx = body.indexOf('#');
  if (hashIdx >= 0) {
    hash = body.slice(hashIdx + 1);
    body = body.slice(0, hashIdx);
  }
  const qIdx = body.indexOf('?');
  if (qIdx >= 0) {
    query = body.slice(qIdx + 1);
    body = body.slice(0, qIdx);
  }
  return { body, query, hash };
}

function parsePort(raw) {
  if (raw === null || raw === undefined || raw === '') return { explicit: false, value: null };
  if (!/^\d+$/.test(raw)) return { explicit: true, value: null, invalid: true };
  const n = Number(raw);
  if (n < 1 || n > 65535) return { explicit: true, value: null, invalid: true };
  return { explicit: true, value: n };
}

// Parse an absolute URI reference. Returns a normalized descriptor or null.
export function parseAbsoluteUrl(input) {
  if (typeof input !== 'string') return null;
  const s = input.trim();
  if (s === '') return null;
  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):([\s\S]*)$/.exec(s);
  if (!schemeMatch) return null;
  const scheme = schemeMatch[1].toLowerCase();
  const { body, query, hash } = splitFragmentQuery(schemeMatch[2]);

  const url = {
    scheme,
    host: '',
    hostDisplay: '',
    portRaw: '',
    port: null, // effective port (defaulted when possible)
    portExplicit: false,
    portInvalid: false,
    path: '',
    query,
    hash,
    opaque: false,
  };

  if (body.startsWith('//')) {
    let authority = body.slice(2);
    let pathPart = '';
    const slash = authority.indexOf('/');
    if (slash >= 0) {
      pathPart = authority.slice(slash);
      authority = authority.slice(0, slash);
    }
    // Strip userinfo.
    const at = authority.lastIndexOf('@');
    if (at >= 0) authority = authority.slice(at + 1);

    let hostRaw = '';
    let portRaw = '';
    if (authority.startsWith('[')) {
      const close = authority.indexOf(']');
      if (close < 0) return null;
      hostRaw = authority.slice(1, close).toLowerCase();
      const tail = authority.slice(close + 1);
      if (tail.startsWith(':')) portRaw = tail.slice(1);
      else if (tail !== '') return null;
      url.hostDisplay = '[' + hostRaw + ']';
    } else {
      const colon = authority.indexOf(':');
      if (colon >= 0) {
        hostRaw = authority.slice(0, colon).toLowerCase();
        portRaw = authority.slice(colon + 1);
      } else {
        hostRaw = authority.toLowerCase();
      }
      url.hostDisplay = hostRaw;
    }
    url.host = hostRaw;
    url.portRaw = portRaw;
    const portInfo = parsePort(portRaw);
    url.portExplicit = portInfo.explicit;
    url.portInvalid = !!portInfo.invalid;
    url.port = portInfo.value !== null ? portInfo.value : defaultPortForScheme(scheme);
    url.path = pathPart === '' ? '/' : pathPart;
  } else {
    // Opaque / scheme-only payloads such as data:text/plain,... or blob:....
    url.opaque = true;
    url.path = body;
    url.port = defaultPortForScheme(scheme);
  }
  return url;
}

// Validate and normalize the document origin (scheme://host[:port], no path).
export function parseDocumentOrigin(input) {
  const url = parseAbsoluteUrl(input);
  if (!url) return null;
  if (url.scheme !== 'http' && url.scheme !== 'https') return null;
  if (url.host === '') return null;
  if (url.portInvalid) return null;
  if (url.query !== '' || url.hash !== '') return null;
  if (url.path !== '/' && url.path !== '') return null;
  const port = url.port; // already defaulted
  return {
    scheme: url.scheme,
    host: url.host,
    port,
    portExplicit: url.portExplicit,
    href:
      url.scheme +
      '://' +
      url.hostDisplay +
      (url.portExplicit && url.port ? ':' + url.port : ''),
  };
}

function removeDotSegments(path) {
  if (path === '') return '';
  const absolute = path.startsWith('/');
  const out = [];
  for (const seg of path.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (out.length > 0) out.pop();
    } else {
      out.push(seg);
    }
  }
  let result = out.join('/');
  if (absolute) result = '/' + result;
  if (path.endsWith('/') && out.length > 0) result += '/';
  if (absolute && result === '') result = '/';
  return result;
}

// Resolve a request URL (absolute or relative) against the document origin.
// Returns a parsed URL descriptor or null when the value is absent/unparseable.
export function resolveRequestUrl(rawUrl, origin) {
  if (rawUrl === undefined || rawUrl === null) return null;
  if (typeof rawUrl !== 'string') return null;
  const direct = parseAbsoluteUrl(rawUrl);
  if (direct && /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(rawUrl.trim())) {
    // Absolute URI with an explicit scheme.
    return direct;
  }
  if (!origin) return direct;

  const ref = rawUrl.trim();
  if (ref === '') return null;

  if (ref.startsWith('//')) {
    return parseAbsoluteUrl(origin.scheme + ':' + ref);
  }

  const { body: refPath, query, hash } = splitFragmentQuery(ref);
  const baseAuthority = origin.host.includes(':')
    ? '[' + origin.host + ']' + (origin.portExplicit ? ':' + origin.port : '')
    : origin.host + (origin.portExplicit ? ':' + origin.port : '');
  const basePath = '/';
  let resolvedPath;
  if (refPath.startsWith('/')) {
    resolvedPath = removeDotSegments(refPath);
  } else if (refPath === '') {
    resolvedPath = basePath;
  } else {
    const baseDir = basePath.slice(0, basePath.lastIndexOf('/') + 1);
    resolvedPath = removeDotSegments(baseDir + refPath);
  }
  const rebuilt =
    origin.scheme + '://' + baseAuthority + resolvedPath +
    (query !== '' ? '?' + query : '') +
    (hash !== '' ? '#' + hash : '');
  return parseAbsoluteUrl(rebuilt);
}

export function effectivePort(url) {
  if (!url) return null;
  if (url.port !== null && url.port !== undefined) return url.port;
  return defaultPortForScheme(url.scheme);
}
