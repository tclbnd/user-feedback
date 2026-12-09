// Offline validation of form condition expressions. Nothing here is ever
// evaluated against form data: the expression is only checked for grammar and
// field references.
export const unavailable = new Set(["__proto__", "constructor", "prototype"]);

const IDENTIFIER = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
const FUNCTIONS = new Set(["filled", "length", "contains"]);
const MAX_INPUT = 4096;
const MAX_TOKENS = 256;
const MAX_DEPTH = 24;

function tokenize(input) {
  const tokens = [];
  let i = 0;
  while (i < input.length) {
    const c = input[i];
    if (c === " " || c === "\t" || c === "\n" || c === "\r" || c === "\f" || c === "\v") {
      i++;
      continue;
    }
    if (/[A-Za-z_]/.test(c)) {
      let j = i + 1;
      while (j < input.length && /[A-Za-z0-9_]/.test(input[j])) j++;
      tokens.push({ type: "ident", value: input.slice(i, j) });
      i = j;
      continue;
    }
    if (c === '"') {
      let j = i + 1;
      let escaped = false;
      while (j < input.length) {
        const ch = input[j];
        if (escaped) {
          if (!"\"\\/bfnrtu".includes(ch)) return null;
          if (ch === "u") {
            for (let k = 1; k <= 4; k++) {
              if (j + k >= input.length || !/[0-9A-Fa-f]/.test(input[j + k])) return null;
            }
            j += 4;
          }
          escaped = false;
          j++;
        } else if (ch === "\\") {
          escaped = true;
          j++;
        } else if (ch === '"') {
          break;
        } else {
          j++;
        }
      }
      if (j >= input.length) return null;
      let value;
      try {
        value = JSON.parse(input.slice(i, j + 1));
      } catch {
        return null;
      }
      tokens.push({ type: "string", value });
      i = j + 1;
      continue;
    }
    if (/[0-9]/.test(c) || (c === "-" && /[0-9]/.test(input[i + 1] ?? ""))) {
      let j = i + (c === "-" ? 1 : 0);
      while (j < input.length && /[0-9]/.test(input[j])) j++;
      if (input[j] === "." && /[0-9]/.test(input[j + 1] ?? "")) {
        j++;
        while (j < input.length && /[0-9]/.test(input[j])) j++;
      }
      const digits = input.slice(i, j);
      // Leading zeros (e.g. 01) are not part of the grammar.
      const unsigned = digits.startsWith("-") ? digits.slice(1) : digits;
      const whole = unsigned.split(".")[0];
      if (whole.length > 1 && whole[0] === "0") return null;
      const n = Number(digits);
      if (!Number.isFinite(n)) return null;
      tokens.push({ type: "number", value: n });
      i = j;
      continue;
    }
    if (c === ".") {
      tokens.push({ type: "op", value: "." });
      i++;
      continue;
    }
    const two = input.slice(i, i + 2);
    if (two === "==" || two === "!=" || two === "&&" || two === "||" ||
        two === ">=" || two === "<=") {
      tokens.push({ type: "op", value: two });
      i += 2;
      continue;
    }
    if ("()!,".includes(c)) {
      tokens.push({ type: "op", value: c });
      i++;
      continue;
    }
    if (c === ">" || c === "<") {
      tokens.push({ type: "op", value: c });
      i++;
      continue;
    }
    return null;
  }
  return tokens;
}

export function validExpression(input, fieldNames) {
  if (typeof input !== "string") return false;
  if (input.length === 0 || input.length > MAX_INPUT) return false;
  const tokens = tokenize(input);
  if (tokens === null || tokens.length === 0 || tokens.length > MAX_TOKENS) return false;

  let pos = 0;
  let depth = 0;

  const peek = () => tokens[pos];
  const next = () => tokens[pos++];

  function parseOr() {
    if (!parseAnd()) return false;
    while (peek()?.type === "op" && peek().value === "||") {
      next();
      if (!parseAnd()) return false;
    }
    return true;
  }
  function parseAnd() {
    if (!parseEquality()) return false;
    while (peek()?.type === "op" && peek().value === "&&") {
      next();
      if (!parseEquality()) return false;
    }
    return true;
  }
  function parseEquality() {
    if (!parseComparison()) return false;
    while (peek()?.type === "op" && (peek().value === "==" || peek().value === "!=")) {
      next();
      if (!parseComparison()) return false;
    }
    return true;
  }
  function parseComparison() {
    if (!parseUnary()) return false;
    while (peek()?.type === "op" && [">", "<", ">=", "<="].includes(peek().value)) {
      next();
      if (!parseUnary()) return false;
    }
    return true;
  }
  function parseUnary() {
    if (peek()?.type === "op" && peek().value === "!") {
      next();
      if (++depth > MAX_DEPTH) return false;
      const ok = parseUnary();
      depth--;
      return ok;
    }
    return parsePrimary();
  }
  function parseCall(name) {
    // Consume "(" and track call nesting depth.
    next();
    if (++depth > MAX_DEPTH) return false;
    const arity = name === "contains" ? 2 : 1;
    for (let arg = 0; arg < arity; arg++) {
      if (arg > 0) {
        if (!(peek()?.type === "op" && peek().value === ",")) return false;
        next();
      }
      if (!parseOr()) return false;
    }
    depth--;
    if (!(peek()?.type === "op" && peek().value === ")")) return false;
    next();
    return true;
  }
  function parsePrimary() {
    const token = peek();
    if (!token) return false;
    if (token.type === "number" || token.type === "string") {
      next();
      return true;
    }
    if (token.type === "ident") {
      if (token.value === "true" || token.value === "false" || token.value === "null") {
        next();
        return true;
      }
      next();
      // fields.<name> member form.
      if (token.value === "fields") {
        if (!(peek()?.type === "op" && peek().value === ".")) return false;
        next();
        const member = peek();
        if (!member || member.type !== "ident") return false;
        next();
        return IDENTIFIER.test(member.value) && !unavailable.has(member.value) &&
          fieldNames.has(member.value);
      }
      // Function call.
      if (FUNCTIONS.has(token.value)) {
        if (!(peek()?.type === "op" && peek().value === "(")) return false;
        return parseCall(token.value);
      }
      // Bare field reference.
      return IDENTIFIER.test(token.value) && !unavailable.has(token.value) &&
        fieldNames.has(token.value);
    }
    if (token.type === "op" && token.value === "(") {
      next();
      if (++depth > MAX_DEPTH) return false;
      const ok = parseOr();
      depth--;
      if (!ok) return false;
      if (!(peek()?.type === "op" && peek().value === ")")) return false;
      next();
      return true;
    }
    return false;
  }

  if (!parseOr()) return false;
  return pos === tokens.length;
}
