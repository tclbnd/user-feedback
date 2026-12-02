// Basic literal-only GBNF matcher.

export class GrammarError extends Error {
  constructor(message) {
    super(message);
    this.name = "GrammarError";
  }
}

export function compileGrammar(source, startRule = "root") {
  if (typeof source !== "string") throw new GrammarError("Grammar source must be a string");
  const lines = source.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) throw new GrammarError("Empty grammar");
  const map = new Map();
  for (const line of lines) {
    const idx = line.indexOf("::=");
    if (idx < 0) throw new GrammarError(`Expected '::=' in line: ${line}`);
    const name = line.slice(0, idx).trim();
    const rhs = line.slice(idx + 3).trim();
    const alts = rhs.split("|").map((part) => {
      const t = part.trim();
      if (!t.startsWith('"') || !t.endsWith('"') || t.length < 2) {
        throw new GrammarError(`Unsupported expression: ${t}`);
      }
      return t.slice(1, -1);
    });
    map.set(name, alts);
  }
  const literals = map.get(startRule);
  if (!literals) throw new GrammarError(`Missing start rule '${startRule}'`);

  function queryBytes(bytes) {
    const prefix = Buffer.from(bytes).toString("utf8");
    const matching = literals.filter((lit) => lit.startsWith(prefix));
    const prefixValid = matching.length > 0;
    const canEnd = matching.includes(prefix);
    const nextSet = new Set();
    for (const lit of matching) {
      if (lit.length > prefix.length) nextSet.add(lit.charCodeAt(prefix.length));
    }
    const allowed = [...nextSet].sort((a, b) => a - b);
    const ascii = allowed.filter((b) => b >= 0x20 && b <= 0x7E).map((b) => String.fromCharCode(b)).join("");
    return {
      prefix_hex: Buffer.from(bytes).toString("hex"),
      prefix_valid: prefixValid,
      can_end: canEnd,
      in_partial_utf8: false,
      allowed_byte_count: allowed.length,
      allowed_bytes: allowed,
      allowed_ascii: ascii,
    };
  }
  return { ruleCount: map.size, queryBytes };
}

export function evaluateCase(caseObj) {
  if (!caseObj || typeof caseObj !== "object" || typeof caseObj.grammar !== "string") {
    throw new GrammarError("Case must be an object containing a grammar string");
  }
  const fsm = compileGrammar(caseObj.grammar, caseObj.start_rule ?? "root");
  const queries = Array.isArray(caseObj.queries) ? caseObj.queries : [];
  const results = queries.map((q) => {
    const bytes = typeof q.prefix_hex === "string"
      ? Buffer.from(q.prefix_hex, "hex")
      : Buffer.from(typeof q.prefix === "string" ? q.prefix : "", "utf8");
    return fsm.queryBytes(bytes);
  });
  return { valid: true, error: null, rule_count: fsm.ruleCount, results };
}
