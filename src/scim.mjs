// SCIM 2.0 filter evaluator (RFC 7644 §3.4.2.2) and atomic PatchOp engine
// (RFC 7644 §3.5.2). Zero dependencies, ESM.
//
// Filter grammar (RFC 7644 §3.4.2.2, precedence: NOT > AND > OR):
//   orExpr    = andExpr ( "or" andExpr )*
//   andExpr   = notExpr ( "and" notExpr )*
//   notExpr   = [ "not" ] ( "(" orExpr ")" | valuePath | attrExp )
//   valuePath = attrPath "[" valFilter "]" [ "." subAttr ]
//   attrExp   = ( attrPath / subAttr ) SP compOp SP compValue
//   compOp    = eq / ne / co / sw / ew / gt / ge / lt / le / pr
//
// Patch grammar (RFC 7644 §3.5.2):
//   PATH     = attrPath | valuePath [ "." subAttr ] | subAttr
//   attrPath = [ schema-uri ":" ] attr [ "." subAttr ]

export class ScimError extends Error {
  constructor(scimType, message) {
    super(message);
    this.name = "ScimError";
    this.scimType = scimType;
  }
}

const URN_RE = /^urn:[a-z0-9][a-z0-9-]{0,31}:[^\s]+$/i;
const NAME_RE = /^[A-Za-z_$][A-Za-z0-9_$-]*$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/;

const COMP_OPS = new Set(["eq", "ne", "co", "sw", "ew", "gt", "ge", "lt", "le", "pr"]);
const PATCH_OP_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp";

// ---------------------------------------------------------------------------
// Tokenizer
// ---------------------------------------------------------------------------

function tokenize(expr) {
  const tokens = [];
  let i = 0;
  const n = expr.length;
  while (i < n) {
    const ch = expr[i];
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      i += 1;
      continue;
    }
    if (ch === "(" || ch === ")" || ch === "[" || ch === "]" || ch === ".") {
      tokens.push({ type: ch, value: ch });
      i += 1;
      continue;
    }
    if (ch === '"') {
      let j = i + 1;
      let raw = "";
      while (j < n && expr[j] !== '"') {
        if (expr[j] === "\\") {
          if (j + 1 >= n) throw new ScimError("invalidFilter", "Unterminated string escape");
          raw += expr[j + 1];
          j += 2;
        } else {
          raw += expr[j];
          j += 1;
        }
      }
      if (j >= n) throw new ScimError("invalidFilter", "Unterminated string literal");
      tokens.push({ type: "string", value: raw });
      i = j + 1;
      continue;
    }
    if (ch === "-" || (ch >= "0" && ch <= "9")) {
      let j = i;
      if (expr[j] === "-") j += 1;
      let seenDot = false;
      let seenE = false;
      while (j < n) {
        const c = expr[j];
        if (c >= "0" && c <= "9") {
          j += 1;
        } else if (c === "." && !seenDot && !seenE) {
          seenDot = true;
          j += 1;
        } else if ((c === "e" || c === "E") && !seenE) {
          seenE = true;
          j += 1;
          if (expr[j] === "+" || expr[j] === "-") j += 1;
        } else {
          break;
        }
      }
      // A digit-led token followed by ':' is a schema-URI segment
      // (URNs contain versions such as "...:2.0:User"), not a number.
      if (expr[j] === ":") {
        while (j < n) {
          const c = expr[j];
          if (c === "." || c === "[" || c === "]" || c === " " || c === "(" || c === ")") break;
          j += 1;
        }
        tokens.push({ type: "name", value: expr.slice(i, j) });
        i = j;
        continue;
      }
      const text = expr.slice(i, j);
      const num = Number(text);
      if (!Number.isFinite(num)) throw new ScimError("invalidFilter", "Invalid number: " + text);
      tokens.push({ type: "number", value: num });
      i = j;
      continue;
    }
    if ((ch >= "A" && ch <= "Z") || (ch >= "a" && ch <= "z") || ch === "_" || ch === "$") {
      let j = i + 1;
      // Colons stay inside the word so a schema-URI prefixed path
      // (urn:ietf:params:...:attr) arrives as a single token.
      while (j < n) {
        const c = expr[j];
        if (c === "." || c === "[" || c === "]" || c === " " || c === "(" || c === ")") break;
        j += 1;
      }
      const word = expr.slice(i, j);
      const lower = word.toLowerCase();
      if (lower === "and" || lower === "or" || lower === "not") {
        tokens.push({ type: lower, value: lower });
      } else if (lower === "true" || lower === "false") {
        tokens.push({ type: "boolean", value: lower === "true" });
      } else if (lower === "null") {
        tokens.push({ type: "null", value: null });
      } else if (COMP_OPS.has(lower)) {
        tokens.push({ type: "op", value: lower });
      } else {
        tokens.push({ type: "name", value: word });
      }
      i = j;
      continue;
    }
    throw new ScimError("invalidFilter", "Unexpected character in filter: " + ch);
  }
  return tokens;
}

// ---------------------------------------------------------------------------
// Parser (filters and patch paths share the attrPath grammar)
// ---------------------------------------------------------------------------

class Parser {
  constructor(tokens, errorType) {
    this.tokens = tokens;
    this.pos = 0;
    this.errorType = errorType; // "invalidFilter" | "invalidPath"
  }

  fail(message) {
    throw new ScimError(this.errorType, message);
  }

  peek() {
    return this.tokens[this.pos] ?? null;
  }

  next() {
    const t = this.tokens[this.pos];
    if (!t) this.fail("Unexpected end of expression");
    this.pos += 1;
    return t;
  }

  expect(type) {
    const t = this.next();
    if (t.type !== type) this.fail("Expected '" + type + "' but found '" + t.value + "'");
    return t;
  }

  parseOr() {
    let node = this.parseAnd();
    while (this.peek()?.type === "or") {
      this.next();
      node = { type: "or", left: node, right: this.parseAnd() };
    }
    return node;
  }

  parseAnd() {
    let node = this.parseNot();
    while (this.peek()?.type === "and") {
      this.next();
      node = { type: "and", left: node, right: this.parseNot() };
    }
    return node;
  }

  parseNot() {
    if (this.peek()?.type === "not") {
      this.next();
      return { type: "not", child: this.parseNot() };
    }
    if (this.peek()?.type === "(") {
      this.next();
      const inner = this.parseOr();
      this.expect(")");
      return inner;
    }
    return this.parseTerminal();
  }

  parseTerminal() {
    const path = this.parseAttrPath();
    if (this.peek()?.type === "[") {
      this.next();
      const filter = this.parseOr();
      this.expect("]");
      let tailSubAttr = null;
      if (this.peek()?.type === ".") {
        this.next();
        tailSubAttr = this.expect("name").value;
      }
      return { type: "valuePath", path, filter, tailSubAttr };
    }
    const opTok = this.peek();
    if (!opTok || opTok.type !== "op") {
      this.fail("Expected comparison operator after '" + path.attr + "'");
    }
    this.next();
    if (opTok.value === "pr") {
      return { type: "comp", path, op: "pr", value: null };
    }
    const value = this.parseCompValue();
    return { type: "comp", path, op: opTok.value, value };
  }

  parseCompValue() {
    const t = this.next();
    if (t.type === "string" || t.type === "number" || t.type === "boolean" || t.type === "null") {
      return t.value;
    }
    this.fail("Expected literal value but found '" + t.value + "'");
  }

  parseAttrPath() {
    const first = this.expect("name");
    let uri = null;
    let attr;
    let subAttr = null;
    if (/^urn:/i.test(first.value) && first.value.includes(":")) {
      // attrPath = [ schema-uri ":" ] attr — split at the final colon because
      // attribute names themselves never contain a colon.
      const idx = first.value.lastIndexOf(":");
      uri = first.value.slice(0, idx);
      attr = first.value.slice(idx + 1);
      if (!attr) this.fail("Schema URI prefix must be followed by an attribute name");
    } else {
      if (!NAME_RE.test(first.value)) this.fail("Invalid attribute name '" + first.value + "'");
      attr = first.value;
    }
    if (this.peek()?.type === ".") {
      this.next();
      subAttr = this.expect("name").value;
    }
    return { uri, attr, subAttr };
  }

  parsePatchPath() {
    const path = this.parseAttrPath();
    let filter = null;
    let tailSubAttr = null;
    if (this.peek()?.type === "[") {
      this.next();
      filter = this.parseOr();
      this.expect("]");
      if (this.peek()?.type === ".") {
        this.next();
        tailSubAttr = this.expect("name").value;
      }
    }
    if (this.pos !== this.tokens.length) {
      this.fail("Unexpected trailing token '" + (this.peek()?.value ?? "") + "'");
    }
    return { uri: path.uri, attr: path.attr, subAttr: path.subAttr, filter, tailSubAttr };
  }
}

// ---------------------------------------------------------------------------
// Public filter/path parsing
// ---------------------------------------------------------------------------

const filterCache = new Map();

export function parseFilter(expr) {
  if (typeof expr !== "string" || !expr.trim()) {
    throw new ScimError("invalidFilter", "Filter must be a non-empty string");
  }
  const cached = filterCache.get(expr);
  if (cached) return cached;
  const parser = new Parser(tokenize(expr), "invalidFilter");
  const ast = parser.parseOr();
  if (parser.pos !== parser.tokens.length) {
    throw new ScimError("invalidFilter", "Unexpected trailing token '" + (parser.peek()?.value ?? "") + "'");
  }
  filterCache.set(expr, ast);
  return ast;
}

export function parsePath(raw) {
  if (typeof raw !== "string" || !raw.trim()) {
    throw new ScimError("invalidPath", "Path must be a non-empty string");
  }
  const parser = new Parser(tokenize(raw), "invalidPath");
  return parser.parsePatchPath();
}

// ---------------------------------------------------------------------------
// Filter evaluation (RFC 7644 §3.4.2.2)
// ---------------------------------------------------------------------------

function findKeyCI(obj, name) {
  if (!obj || typeof obj !== "object") return null;
  const lower = name.toLowerCase();
  for (const k of Object.keys(obj)) {
    if (k.toLowerCase() === lower) return k;
  }
  return null;
}

function getPathValue(resource, node) {
  let container;
  let attrName;
  if (node.uri) {
    const extKey = findKeyCI(resource, node.uri);
    if (extKey === null) return [];
    container = resource[extKey];
    if (!container || typeof container !== "object" || Array.isArray(container)) return [];
    const subKey = findKeyCI(container, node.attr);
    if (subKey === null) return [];
    attrName = subKey;
  } else {
    container = resource;
    const key = findKeyCI(resource, node.attr);
    if (key === null) return [];
    attrName = key;
  }
  let values = container[attrName];
  if (!Array.isArray(values)) values = [values];
  if (!node.subAttr) return values;
  const out = [];
  for (const v of values) {
    if (v && typeof v === "object" && !Array.isArray(v)) {
      const sk = findKeyCI(v, node.subAttr);
      out.push(sk === null ? undefined : v[sk]);
    } else {
      out.push(undefined);
    }
  }
  return out;
}

function schemaFor(schema, uri, attr, subAttr) {
  if (!schema) return null;
  const full = uri
    ? uri + ":" + attr + (subAttr ? "." + subAttr : "")
    : attr + (subAttr ? "." + subAttr : "");
  const lower = full.toLowerCase();
  for (const [key, def] of Object.entries(schema)) {
    if (key.toLowerCase() === lower) return def;
  }
  return null;
}

function isCaseExact(schema, pathNode) {
  const def = schemaFor(schema, pathNode.uri, pathNode.attr, pathNode.subAttr);
  return def?.caseExact === true;
}

function strCompare(a, b, op, caseExact) {
  const x = caseExact ? a : a.toLowerCase();
  const y = caseExact ? b : b.toLowerCase();
  switch (op) {
    case "eq": return x === y;
    case "ne": return x !== y;
    case "co": return x.includes(y);
    case "sw": return x.startsWith(y);
    case "ew": return x.endsWith(y);
    default: return false;
  }
}

function isDateString(v) {
  return typeof v === "string" && DATE_RE.test(v) && !Number.isNaN(Date.parse(v));
}

// RFC 7644 §2.3.2.2: ordering operators on Boolean or Null are invalid.
function compareOrder(a, b, op) {
  if (typeof a === "boolean" || a === null || typeof b === "boolean" || b === null) {
    throw new ScimError("invalidFilter", "Operator '" + op + "' cannot be applied to boolean/null values");
  }
  let cmp;
  if (isDateString(a) && isDateString(b)) {
    cmp = Date.parse(a) - Date.parse(b);
  } else if (typeof a === "number" && typeof b === "number") {
    cmp = a - b;
  } else if (typeof a === "string" && typeof b === "string") {
    cmp = a < b ? -1 : a > b ? 1 : 0;
  } else {
    throw new ScimError("invalidFilter", "Operator '" + op + "' cannot compare values of different types");
  }
  switch (op) {
    case "gt": return cmp > 0;
    case "ge": return cmp >= 0;
    case "lt": return cmp < 0;
    case "le": return cmp <= 0;
    default: return false;
  }
}

function scalarTest(actual, op, expected, caseExact) {
  if (op === "pr") {
    return actual !== undefined && actual !== null && actual !== "";
  }
  if (actual === undefined || actual === null) return false;
  if (op === "eq" || op === "ne") {
    let hit;
    if (typeof actual === "string" && typeof expected === "string") {
      hit = strCompare(actual, expected, "eq", caseExact);
    } else {
      hit = actual === expected;
    }
    return op === "eq" ? hit : !hit;
  }
  if (typeof actual === "string" && typeof expected === "string") {
    return strCompare(actual, expected, op, caseExact);
  }
  return compareOrder(actual, expected, op);
}

function evaluateAST(node, resource, schema) {
  if (node.type === "and") {
    return evaluateAST(node.left, resource, schema) && evaluateAST(node.right, resource, schema);
  }
  if (node.type === "or") {
    return evaluateAST(node.left, resource, schema) || evaluateAST(node.right, resource, schema);
  }
  if (node.type === "not") {
    return !evaluateAST(node.child, resource, schema);
  }
  if (node.type === "valuePath") {
    const candidates = getPathValue(resource, node.path);
    let matched = candidates.filter(
      (c) => c && typeof c === "object" && !Array.isArray(c) && evaluateAST(node.filter, c, schema),
    );
    if (node.tailSubAttr) {
      matched = matched.filter((c) => {
        const sk = findKeyCI(c, node.tailSubAttr);
        return sk !== null && c[sk] !== undefined && c[sk] !== null && c[sk] !== "";
      });
    }
    return matched.length > 0;
  }
  // comp node
  const values = getPathValue(resource, node.path);
  const caseExact = isCaseExact(schema, node.path);
  if (node.op === "pr") {
    return values.some((v) => scalarTest(v, "pr", null, caseExact));
  }
  return values.some((v) => scalarTest(v, node.op, node.value, caseExact));
}

export function evaluateFilter(expr, target, schema) {
  if (!target || typeof target !== "object" || Array.isArray(target)) {
    throw new ScimError("invalidFilter", "Filter target must be a resource object");
  }
  const ast = typeof expr === "string" ? parseFilter(expr) : expr;
  return evaluateAST(ast, target, schema ?? null);
}

// ---------------------------------------------------------------------------
// PatchOp engine (RFC 7644 §3.5.2) — atomic: every mutation runs on a clone.
// ---------------------------------------------------------------------------

function deepClone(v) {
  return v === undefined ? v : structuredClone(v);
}

function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

function deepEqual(a, b) {
  if (a === b) return true;
  if (typeof a !== typeof b) return false;
  if (a === null || b === null) return a === b;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, idx) => deepEqual(item, b[idx]));
  }
  if (typeof a === "object") {
    const ak = Object.keys(a);
    const bk = Object.keys(b);
    if (ak.length !== bk.length) return false;
    return ak.every((k) => deepEqual(a[k], b[k]));
  }
  return false;
}

function isPopulated(v) {
  if (v === undefined || v === null || v === "") return false;
  if (Array.isArray(v) && v.length === 0) return false;
  if (isPlainObject(v) && Object.keys(v).length === 0) return false;
  return true;
}

function getMutability(schema, uri, attr, subAttr = null) {
  if (!schema) return null;
  const def = schemaFor(schema, uri, attr, subAttr);
  return def?.mutability ?? null;
}

function isRequired(schema, uri, attr, subAttr = null) {
  if (!schema) return false;
  return schemaFor(schema, uri, attr, subAttr)?.required === true;
}

// id/meta are always readOnly (RFC 7644 §3.1 and the core schema definitions).
function checkWritable(uri, attr, subAttr, schema) {
  if (!uri && (attr.toLowerCase() === "id" || attr.toLowerCase() === "meta")) {
    throw new ScimError("mutability", "Attribute '" + attr + "' is readOnly");
  }
  if (getMutability(schema, uri, attr, subAttr) === "readOnly") {
    const label = subAttr ? attr + "." + subAttr : attr;
    throw new ScimError("mutability", "Attribute '" + label + "' is readOnly");
  }
}

function checkImmutable(uri, attr, subAttr, current, schema) {
  if (getMutability(schema, uri, attr, subAttr) !== "immutable") return;
  if (isPopulated(current)) {
    const label = subAttr ? attr + "." + subAttr : attr;
    throw new ScimError("mutability", "Attribute '" + label + "' is immutable and already populated");
  }
}

function checkRemovable(uri, attr, subAttr, current, schema) {
  if (!uri && (attr.toLowerCase() === "id" || attr.toLowerCase() === "meta")) {
    throw new ScimError("mutability", "Attribute '" + attr + "' is readOnly and cannot be removed");
  }
  const mut = getMutability(schema, uri, attr, subAttr);
  if (mut === "readOnly") {
    const label = subAttr ? attr + "." + subAttr : attr;
    throw new ScimError("mutability", "Attribute '" + label + "' is readOnly and cannot be removed");
  }
  if (mut === "immutable" && isPopulated(current)) {
    const label = subAttr ? attr + "." + subAttr : attr;
    throw new ScimError("mutability", "Attribute '" + label + "' is immutable and cannot be removed");
  }
  if (isRequired(schema, uri, attr, subAttr) && isPopulated(current)) {
    const label = subAttr ? attr + "." + subAttr : attr;
    throw new ScimError("mutability", "Attribute '" + label + "' is required and cannot be removed");
  }
}

function locateContainer(resource, uri, attr) {
  if (uri) {
    let extKey = findKeyCI(resource, uri);
    if (extKey === null) {
      resource[uri] = {};
      extKey = uri;
    }
    if (!isPlainObject(resource[extKey])) {
      throw new ScimError("invalidPath", "Schema URN '" + uri + "' does not address an extension object");
    }
    return { container: resource[extKey], key: findKeyCI(resource[extKey], attr) };
  }
  return { container: resource, key: findKeyCI(resource, attr) };
}

function locateMatches(resource, parsed) {
  const { container, key } = locateContainer(resource, parsed.uri, parsed.attr);
  if (key === null) return [];
  const current = container[key];
  if (!Array.isArray(current)) {
    throw new ScimError("invalidFilter", "valuePath filter requires multi-valued attribute '" + parsed.attr + "'");
  }
  return current
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => isPlainObject(item) && evaluateAST(parsed.filter, item, null));
}

// RFC 7644 §2.4: "The service provider SHALL only allow one instance of each
// type of attribute ... to be 'primary' = 'true'." Uniqueness is therefore
// scoped to the entry's `type`; entries without a type share one group.
function enforcePrimarySiblings(arr) {
  const typeOf = (item) => {
    const tk = findKeyCI(item, "type");
    return tk === null || item[tk] === undefined || item[tk] === null
      ? null
      : String(item[tk]).toLowerCase();
  };
  for (const item of arr) {
    if (!isPlainObject(item)) continue;
    const pk = findKeyCI(item, "primary");
    if (pk === null || item[pk] !== true) continue;
    const group = typeOf(item);
    for (const other of arr) {
      if (other === item || !isPlainObject(other)) continue;
      if (typeOf(other) !== group) continue;
      const ok = findKeyCI(other, "primary");
      if (ok !== null) other[ok] = false;
    }
  }
}

function dedupeAppend(arr, values) {
  for (const v of values) {
    if (!arr.some((existing) => deepEqual(existing, v))) arr.push(v);
  }
}

function ensureExtensionSchema(resource, uri) {
  if (!uri) return;
  const key = findKeyCI(resource, "schemas");
  let list = key === null ? undefined : resource[key];
  if (!Array.isArray(list)) {
    resource.schemas = [];
    list = resource.schemas;
  }
  if (!list.some((s) => typeof s === "string" && s.toLowerCase() === uri.toLowerCase())) {
    list.push(uri);
  }
}

function pruneEmptyExtensions(resource) {
  if (!Array.isArray(resource.schemas)) return;
  const uris = resource.schemas.filter((s) => typeof s === "string" && s.toLowerCase().startsWith("urn:"));
  for (const uri of uris) {
    const key = findKeyCI(resource, uri);
    if (key === null) continue;
    const ext = resource[key];
    if (isPlainObject(ext) && Object.keys(ext).length === 0) {
      delete resource[key];
      resource.schemas = resource.schemas.filter((s) => s !== uri);
    }
  }
}

function writeSubAttr(container, key, subAttr, value, schema, uri, attr) {
  const current = container[key];
  if (isPlainObject(current)) {
    const sk = findKeyCI(current, subAttr) ?? subAttr;
    checkImmutable(uri, attr, subAttr, current[sk], schema);
    current[sk] = value;
  } else if (Array.isArray(current)) {
    throw new ScimError(
      "invalidPath",
      "Cannot set sub-attribute '" + subAttr + "' on multi-valued attribute without a valuePath filter",
    );
  } else {
    checkImmutable(uri, attr, null, current, schema);
    container[key] = { [subAttr]: value };
  }
}

function mergeAddInto(existing, value) {
  if (Array.isArray(existing)) {
    dedupeAppend(existing, Array.isArray(value) ? value : [value]);
  } else if (isPlainObject(existing) && isPlainObject(value)) {
    for (const [k, v] of Object.entries(value)) {
      if (k in existing) {
        existing[k] = mergeAddInto(existing[k], v);
      } else {
        existing[k] = deepClone(v);
      }
    }
  } else if (existing === undefined || existing === null) {
    return deepClone(value);
  } else {
    // Singular attribute already has a value: add replaces it (RFC 7644 §3.5.2.1).
    return deepClone(value);
  }
  return existing;
}

function mergeReplaceInto(existing, value) {
  if (isPlainObject(existing) && isPlainObject(value)) {
    for (const [k, v] of Object.entries(value)) {
      existing[k] = k in existing ? mergeReplaceInto(existing[k], v) : deepClone(v);
    }
    return existing;
  }
  return deepClone(value);
}

function doAdd(resource, parsed, value, schema) {
  const { container, key } = locateContainer(resource, parsed.uri, parsed.attr);
  const actualKey = key ?? parsed.attr;

  if (parsed.filter) {
    const matches = locateMatches(resource, parsed);
    if (parsed.tailSubAttr) {
      for (const { item } of matches) {
        const sk = findKeyCI(item, parsed.tailSubAttr) ?? parsed.tailSubAttr;
        checkImmutable(parsed.uri, parsed.attr, parsed.tailSubAttr, item[sk], schema);
        item[sk] = deepClone(value);
      }
      if (matches.length) enforcePrimarySiblings(container[actualKey]);
      return;
    }
    if (!isPlainObject(value)) {
      throw new ScimError("invalidValue", "add through a valuePath requires an object of sub-attributes");
    }
    for (const { item } of matches) {
      for (const [sk, sv] of Object.entries(value)) {
        const realSk = findKeyCI(item, sk) ?? sk;
        checkImmutable(parsed.uri, parsed.attr, sk, item[realSk], schema);
        item[realSk] = deepClone(sv);
      }
    }
    if (matches.length) enforcePrimarySiblings(container[actualKey]);
    return;
  }

  if (parsed.subAttr) {
    checkWritable(parsed.uri, parsed.attr, parsed.subAttr, schema);
    const current = key === null ? undefined : container[actualKey];
    checkImmutable(
      parsed.uri,
      parsed.attr,
      parsed.subAttr,
      isPlainObject(current) ? current[parsed.subAttr] : undefined,
      schema,
    );
    writeSubAttr(container, actualKey, parsed.subAttr, deepClone(value), schema, parsed.uri, parsed.attr);
    ensureExtensionSchema(resource, parsed.uri);
    return;
  }

  checkWritable(parsed.uri, parsed.attr, null, schema);
  const current = key === null ? undefined : container[actualKey];
  checkImmutable(parsed.uri, parsed.attr, null, current, schema);
  if (Array.isArray(current)) {
    const incoming = Array.isArray(value) ? value : [value];
    dedupeAppend(current, deepClone(incoming));
    enforcePrimarySiblings(current);
  } else {
    const merged = mergeAddInto(current, deepClone(value));
    container[actualKey] = merged;
    if (Array.isArray(merged)) enforcePrimarySiblings(merged);
  }
  ensureExtensionSchema(resource, parsed.uri);
}

function doReplace(resource, parsed, value, schema) {
  const { container, key } = locateContainer(resource, parsed.uri, parsed.attr);
  const actualKey = key ?? parsed.attr;

  if (parsed.filter) {
    const matches = locateMatches(resource, parsed);
    if (matches.length === 0) {
      throw new ScimError("noTarget", "valuePath matched no items");
    }
    if (parsed.tailSubAttr) {
      for (const { item } of matches) {
        const sk = findKeyCI(item, parsed.tailSubAttr) ?? parsed.tailSubAttr;
        checkWritable(parsed.uri, parsed.attr, parsed.tailSubAttr, schema);
        checkImmutable(parsed.uri, parsed.attr, parsed.tailSubAttr, item[sk], schema);
        item[sk] = deepClone(value);
      }
      enforcePrimarySiblings(container[actualKey]);
      return;
    }
    if (matches.length > 1) {
      throw new ScimError("tooMany", "replace without sub-attribute matched more than one item");
    }
    if (!isPlainObject(value)) {
      throw new ScimError("invalidValue", "replacing a complex item requires an object value");
    }
    const target = matches[0].item;
    for (const sk of Object.keys(value)) {
      const realSk = findKeyCI(target, sk) ?? sk;
      checkWritable(parsed.uri, parsed.attr, sk, schema);
      checkImmutable(parsed.uri, parsed.attr, sk, target[realSk], schema);
    }
    Object.assign(target, deepClone(value));
    enforcePrimarySiblings(container[actualKey]);
    return;
  }

  if (parsed.subAttr) {
    checkWritable(parsed.uri, parsed.attr, parsed.subAttr, schema);
    const current = key === null ? undefined : container[actualKey];
    checkImmutable(
      parsed.uri,
      parsed.attr,
      parsed.subAttr,
      isPlainObject(current) ? current[parsed.subAttr] : undefined,
      schema,
    );
    writeSubAttr(container, actualKey, parsed.subAttr, deepClone(value), schema, parsed.uri, parsed.attr);
    ensureExtensionSchema(resource, parsed.uri);
    return;
  }

  checkWritable(parsed.uri, parsed.attr, null, schema);
  const current = key === null ? undefined : container[actualKey];
  checkImmutable(parsed.uri, parsed.attr, null, current, schema);
  const merged = mergeReplaceInto(current, deepClone(value));
  container[actualKey] = merged;
  if (Array.isArray(merged)) enforcePrimarySiblings(merged);
  ensureExtensionSchema(resource, parsed.uri);
}

function doRemove(resource, parsed, schema) {
  const { container, key } = locateContainer(resource, parsed.uri, parsed.attr);
  if (key === null) {
    throw new ScimError("noTarget", "Attribute '" + parsed.attr + "' does not exist");
  }
  const actualKey = key;
  const current = container[actualKey];

  if (parsed.filter) {
    const matches = locateMatches(resource, parsed);
    if (matches.length === 0) {
      throw new ScimError("noTarget", "valuePath matched no items");
    }
    const arr = container[actualKey];
    if (parsed.tailSubAttr) {
      for (const { item } of matches) {
        const sk = findKeyCI(item, parsed.tailSubAttr);
        if (sk === null) continue;
        checkRemovable(parsed.uri, parsed.attr, parsed.tailSubAttr, item[sk], schema);
      }
      for (const { item } of matches) {
        const sk = findKeyCI(item, parsed.tailSubAttr);
        if (sk !== null) delete item[sk];
      }
    } else {
      for (const { item } of matches) {
        checkRemovable(parsed.uri, parsed.attr, null, item, schema);
      }
      const indexes = new Set(matches.map((m) => m.index));
      container[actualKey] = arr.filter((_, idx) => !indexes.has(idx));
      if (container[actualKey].length === 0) delete container[actualKey];
    }
    pruneEmptyExtensions(resource);
    return;
  }

  if (parsed.subAttr) {
    if (!isPlainObject(current)) {
      throw new ScimError("noTarget", "Sub-attribute '" + parsed.subAttr + "' does not exist");
    }
    const sk = findKeyCI(current, parsed.subAttr);
    if (sk === null) {
      throw new ScimError("noTarget", "Sub-attribute '" + parsed.subAttr + "' does not exist");
    }
    checkRemovable(parsed.uri, parsed.attr, parsed.subAttr, current[sk], schema);
    delete current[sk];
    pruneEmptyExtensions(resource);
    return;
  }

  checkRemovable(parsed.uri, parsed.attr, null, current, schema);
  delete container[actualKey];
  pruneEmptyExtensions(resource);
}

function applyNoPath(resource, op, value, schema) {
  if (!isPlainObject(value)) {
    throw new ScimError("invalidValue", op + " without a path requires an object value");
  }
  for (const [rawKey, rawVal] of Object.entries(value)) {
    if (URN_RE.test(rawKey)) {
      if (!isPlainObject(rawVal)) {
        throw new ScimError("invalidValue", "Extension '" + rawKey + "' must be an object");
      }
      let extKey = findKeyCI(resource, rawKey);
      if (extKey === null) {
        resource[rawKey] = {};
        extKey = rawKey;
      }
      const ext = resource[extKey];
      if (!isPlainObject(ext)) {
        throw new ScimError("invalidValue", "Schema URN '" + rawKey + "' does not address an extension object");
      }
      for (const [attr, v] of Object.entries(rawVal)) {
        const realAttr = findKeyCI(ext, attr) ?? attr;
        const mut = getMutability(schema, rawKey, attr, null);
        if (mut === "readOnly") {
          throw new ScimError("mutability", "Attribute '" + attr + "' is readOnly");
        }
        if (mut === "immutable" && isPopulated(ext[realAttr])) {
          throw new ScimError("mutability", "Attribute '" + attr + "' is immutable and already populated");
        }
        if (op === "add") {
          ext[realAttr] = mergeAddInto(ext[realAttr], deepClone(v));
        } else {
          ext[realAttr] = mergeReplaceInto(ext[realAttr], deepClone(v));
        }
      }
      ensureExtensionSchema(resource, rawKey);
      continue;
    }

    const lower = rawKey.toLowerCase();
    if (lower === "id" || lower === "meta") {
      throw new ScimError("mutability", "Attribute '" + rawKey + "' is readOnly");
    }
    const key = findKeyCI(resource, rawKey) ?? rawKey;
    const mut = getMutability(schema, null, rawKey, null);
    if (mut === "readOnly") {
      throw new ScimError("mutability", "Attribute '" + rawKey + "' is readOnly");
    }
    if (mut === "immutable" && isPopulated(resource[key])) {
      throw new ScimError("mutability", "Attribute '" + rawKey + "' is immutable and already populated");
    }
    if (op === "add") {
      resource[key] = mergeAddInto(resource[key], deepClone(rawVal));
    } else {
      resource[key] = mergeReplaceInto(resource[key], deepClone(rawVal));
    }
    if (Array.isArray(resource[key])) enforcePrimarySiblings(resource[key]);
  }
}

export function applyPatch(resource, patch, schema = null) {
  if (resource === null || typeof resource !== "object" || Array.isArray(resource)) {
    throw new ScimError("invalidSyntax", "Resource must be an object");
  }
  if (!patch || typeof patch !== "object" || Array.isArray(patch)) {
    throw new ScimError("invalidSyntax", "Patch must be a PatchOp object");
  }
  const schemas = patch.schemas;
  if (!Array.isArray(schemas) || !schemas.some((s) => typeof s === "string" && s.toLowerCase() === PATCH_OP_URN)) {
    throw new ScimError("invalidSyntax", "Patch requires schema '" + PATCH_OP_URN + "'");
  }
  if (!Array.isArray(patch.Operations) || patch.Operations.length === 0) {
    throw new ScimError("invalidSyntax", "Operations must be a non-empty array");
  }

  // Clone first: any failure below leaves the caller's resource untouched.
  const out = structuredClone(resource);

  for (const item of patch.Operations) {
    if (!isPlainObject(item)) {
      throw new ScimError("invalidSyntax", "Each operation must be an object");
    }
    const op = String(item.op ?? "").toLowerCase();
    if (op !== "add" && op !== "replace" && op !== "remove") {
      throw new ScimError("invalidSyntax", "Unsupported operation '" + op + "'");
    }
    const hasPath = typeof item.path === "string" && item.path.trim().length > 0;

    if (op === "remove") {
      if (!hasPath) throw new ScimError("noTarget", "remove requires a path");
      doRemove(out, parsePath(item.path), schema);
      continue;
    }

    if (!("value" in item) || item.value === undefined || item.value === null) {
      throw new ScimError("invalidValue", op + " requires a non-null value");
    }

    if (!hasPath) {
      applyNoPath(out, op, item.value, schema);
      continue;
    }

    const parsed = parsePath(item.path);
    if (op === "add") doAdd(out, parsed, item.value, schema);
    else doReplace(out, parsed, item.value, schema);
  }

  return out;
}

// ---------------------------------------------------------------------------
// Case runner (used by the CLI)
// ---------------------------------------------------------------------------

export function evaluateCase(c) {
  const name = String(c?.name ?? "case");
  const orig = c?.resource ? structuredClone(c.resource) : null;
  try {
    const outRes = c?.patch ? applyPatch(orig, c.patch, c.schema ?? null) : structuredClone(orig);
    const filter_results = (c?.filters || []).map((f) => evaluateFilter(f, outRes, c.schema ?? null));
    return { name, valid: true, scimType: null, error: null, resource: outRes, filter_results };
  } catch (err) {
    const scimType = err instanceof ScimError ? err.scimType : "invalidSyntax";
    return {
      name,
      valid: false,
      scimType,
      error: err?.message ?? String(err),
      resource: orig,
      filter_results: [],
    };
  }
}
