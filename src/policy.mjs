// Content-Security-Policy header parsing.
//
// Rules (README "策略解析与重复指令首条生效"):
//  - split a header on ';', ignore blank segments;
//  - directive names are case-insensitive and lower-cased;
//  - whitespace separates the directive name from its source list;
//  - within ONE header, a repeated directive name is ignored entirely:
//    the FIRST declaration (and its source list) is the effective one.

export function parsePolicy(header) {
  const directives = new Map();
  const order = [];
  if (typeof header !== 'string') {
    return { header: header == null ? '' : String(header), directives, order };
  }
  const segments = header.split(';');
  for (const segment of segments) {
    const trimmed = segment.trim();
    if (trimmed === '') continue;
    const tokens = trimmed.split(/\s+/);
    const name = tokens[0].toLowerCase();
    if (directives.has(name)) continue; // duplicate directive: first wins
    const sources = tokens.slice(1);
    directives.set(name, sources);
    order.push(name);
  }
  return { header, directives, order };
}

export function parsePolicies(headers) {
  return headers.map((h) => parsePolicy(h));
}

// Resolve the effective directive descriptor for a request kind inside one
// parsed policy, walking the documented fallback chain. Returns null when no
// directive in the chain is declared.
export function resolveChainDirective(policy, chain) {
  for (const name of chain) {
    const sources = policy.directives.get(name);
    if (sources !== undefined) {
      return { name, sources };
    }
  }
  return null;
}
