export class TemplateError extends Error {
  constructor(message) {
    super(message);
    this.name = "TemplateError";
  }
}

/* ============================ tokenization ============================ */

// var: groups 1-3, block: 4-6, comment: 7-9  (left mark, body, right mark)
const TAG_RE =
  /\{\{([-+]?)([\s\S]*?)([-+]?)\}\}|\{%([-+]?)([\s\S]*?)([-+]?)\%\}|\{#([-+]?)([\s\S]*?)([-+]?)#\}/g;

function tokenize(template, options) {
  const trimBlocks = options.trim_blocks === true;
  const lstripBlocks = options.lstrip_blocks === true;
  const tokens = [];
  let last = 0;
  let stripAll = false; // `-%}` / `-}}` / `-#}` pending
  let stripNewline = false; // trim_blocks pending

  const pushText = (raw) => {
    let val = raw;
    if (stripAll) {
      val = val.replace(/^\s+/, "");
      stripAll = false;
      stripNewline = false;
    } else if (stripNewline) {
      val = val.replace(/^\r\n|^\r|^\n/, "");
      stripNewline = false;
    }
    if (!val) return;
    const prev = tokens[tokens.length - 1];
    if (prev && prev.type === "text") prev.val += val;
    else tokens.push({ type: "text", val });
  };

  let m;
  while ((m = TAG_RE.exec(template)) !== null) {
    pushText(template.slice(last, m.index));
    last = TAG_RE.lastIndex;
    let type, left, body, right;
    if (m[2] !== undefined) {
      type = "var"; left = m[1]; body = m[2]; right = m[3];
    } else if (m[5] !== undefined) {
      type = "stmt"; left = m[4]; body = m[5]; right = m[6];
    } else {
      type = "comment"; left = m[7]; body = m[8]; right = m[9];
    }
    const isBlock = type !== "var"; // trim_blocks / lstrip_blocks apply to {% %} and {# #}

    // Left whitespace control (static text only, never dynamic output).
    const prev = tokens[tokens.length - 1];
    if (prev && prev.type === "text") {
      if (left === "-") {
        prev.val = prev.val.replace(/\s+$/, "");
      } else if (isBlock && lstripBlocks && left !== "+") {
        // Only spaces/tabs that begin the line (nothing but whitespace since the last newline).
        prev.val = prev.val.replace(/(^|\n)[ \t]+$/, "$1");
      }
    }

    if (type !== "comment") tokens.push({ type, val: body.trim() });

    // Right whitespace control.
    if (right === "-") stripAll = true;
    else if (isBlock && trimBlocks && right !== "+") stripNewline = true;
  }
  pushText(template.slice(last));
  return tokens;
}

/* ============================ expression lexer ============================ */

const MAX_EXPR_TOKENS = 2000;
const MAX_EXPR_DEPTH = 200;

function lexExpr(src) {
  const tokens = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (c === " " || c === "\t" || c === "\n" || c === "\r" || c === "\f" || c === "\v") {
      i++;
      continue;
    }
    if (c === "'" || c === '"') {
      let j = i + 1;
      let out = "";
      let closed = false;
      while (j < src.length) {
        const ch = src[j];
        if (ch === "\\") {
          const n = src[j + 1];
          if (n === "n") out += "\n";
          else if (n === "t") out += "\t";
          else if (n === "r") out += "\r";
          else if (n === undefined) throw new TemplateError("Unterminated string literal");
          else out += n; // \\, \', \" and any other escaped char
          j += 2;
          continue;
        }
        if (ch === c) {
          closed = true;
          break;
        }
        out += ch;
        j++;
      }
      if (!closed) throw new TemplateError("Unterminated string literal");
      tokens.push({ t: "str", v: out });
      i = j + 1;
      continue;
    }
    if (c >= "0" && c <= "9") {
      const m = /^[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/.exec(src.slice(i));
      tokens.push({ t: "num", v: Number(m[0]) });
      i += m[0].length;
      continue;
    }
    if (/[A-Za-z_]/.test(c)) {
      const m = /^[A-Za-z_][A-Za-z0-9_]*/.exec(src.slice(i));
      tokens.push({ t: "name", v: m[0] });
      i += m[0].length;
      continue;
    }
    const two = src.slice(i, i + 2);
    if (two === "==" || two === "!=" || two === "<=" || two === ">=" || two === "//" || two === "**") {
      tokens.push({ t: "op", v: two });
      i += 2;
      continue;
    }
    if ("+-*/%~()[]{},:.|<>=".includes(c)) {
      tokens.push({ t: "op", v: c });
      i += 1;
      continue;
    }
    throw new TemplateError(`Unexpected character '${c}' in expression`);
  }
  if (tokens.length > MAX_EXPR_TOKENS) throw new TemplateError("Expression too large");
  tokens.push({ t: "eof", v: "" });
  return tokens;
}

/* ============================ expression parser ============================ */
// Precedence (low -> high), mirroring Jinja2:
// conditional `a if c else b` < or < and < not < comparison (`==`,`in`,`is`,...)
// < add (`+`,`-`) < concat (`~`) < mul (`*`,`/`,`//`,`%`) < pow (`**`)
// < unary (`-`,`+`) < postfix (`.attr`, `[i]`, `[a:b:c]`, call, `|filter`).

class ExprParser {
  constructor(src) {
    this.toks = lexExpr(src);
    this.pos = 0;
    this.depth = 0;
  }
  peek() {
    return this.toks[this.pos];
  }
  peekAt(n) {
    return this.toks[this.pos + n] ?? { t: "eof", v: "" };
  }
  next() {
    return this.toks[this.pos++];
  }
  isKw(v) {
    const t = this.peek();
    return t.t === "name" && t.v === v;
  }
  expectOp(op) {
    const t = this.next();
    if (t.t !== "op" || t.v !== op) throw new TemplateError(`Expected '${op}' in expression`);
  }

  parseCondExpr() {
    this.depth++;
    if (this.depth > MAX_EXPR_DEPTH) throw new TemplateError("Expression nesting too deep");
    try {
      const expr = this.parseOr();
      if (this.isKw("if")) {
        this.next();
        const cond = this.parseOr();
        let alt = { t: "undef" };
        if (this.isKw("else")) {
          this.next();
          alt = this.parseCondExpr();
        }
        return { t: "cond", cond, then: expr, else: alt };
      }
      return expr;
    } finally {
      this.depth--;
    }
  }

  parseOr() {
    let l = this.parseAnd();
    while (this.isKw("or")) {
      this.next();
      l = { t: "or", l, r: this.parseAnd() };
    }
    return l;
  }

  parseAnd() {
    let l = this.parseNot();
    while (this.isKw("and")) {
      this.next();
      l = { t: "and", l, r: this.parseNot() };
    }
    return l;
  }

  parseNot() {
    if (this.isKw("not")) {
      this.next();
      return { t: "not", e: this.parseNot() };
    }
    return this.parseCompare();
  }

  parseCompare() {
    let l = this.parseAdd();
    for (;;) {
      const t = this.peek();
      if (
        t.t === "op" &&
        (t.v === "==" || t.v === "!=" || t.v === "<" || t.v === "<=" || t.v === ">" || t.v === ">=")
      ) {
        this.next();
        l = { t: "cmp", op: t.v, l, r: this.parseAdd() };
      } else if (this.isKw("in")) {
        this.next();
        l = { t: "cmp", op: "in", l, r: this.parseAdd() };
      } else if (this.isKw("not") && this.peekAt(1).t === "name" && this.peekAt(1).v === "in") {
        this.next();
        this.next();
        l = { t: "cmp", op: "not in", l, r: this.parseAdd() };
      } else if (this.isKw("is")) {
        this.next();
        let neg = false;
        if (this.isKw("not")) {
          this.next();
          neg = true;
        }
        const nameTok = this.next();
        if (nameTok.t !== "name") throw new TemplateError("Expected test name after 'is'");
        l = { t: "istest", name: nameTok.v, neg, l };
      } else {
        break;
      }
    }
    return l;
  }

  parseAdd() {
    let l = this.parseConcat();
    while (this.peek().t === "op" && (this.peek().v === "+" || this.peek().v === "-")) {
      const op = this.next().v;
      l = { t: "bin", op, l, r: this.parseConcat() };
    }
    return l;
  }

  parseConcat() {
    let l = this.parseMul();
    while (this.peek().t === "op" && this.peek().v === "~") {
      this.next();
      l = { t: "bin", op: "~", l, r: this.parseMul() };
    }
    return l;
  }

  parseMul() {
    let l = this.parsePow();
    while (
      this.peek().t === "op" &&
      (this.peek().v === "*" || this.peek().v === "/" || this.peek().v === "//" || this.peek().v === "%")
    ) {
      const op = this.next().v;
      l = { t: "bin", op, l, r: this.parsePow() };
    }
    return l;
  }

  parsePow() {
    const base = this.parseUnary();
    if (this.peek().t === "op" && this.peek().v === "**") {
      this.next();
      return { t: "bin", op: "**", l: base, r: this.parsePow() }; // right associative
    }
    return base;
  }

  parseUnary() {
    const t = this.peek();
    if (t.t === "op" && (t.v === "-" || t.v === "+")) {
      this.next();
      // Operand binds looser than `**`: -2 ** 2 === -(2 ** 2), like Python.
      return { t: "unary", op: t.v, e: this.parsePow() };
    }
    return this.parseFilterExpr();
  }

  parseFilterExpr() {
    let node = this.parsePostfix();
    while (this.peek().t === "op" && this.peek().v === "|") {
      this.next();
      const nameTok = this.next();
      if (nameTok.t !== "name") throw new TemplateError("Expected filter name after '|'");
      let args = [];
      let kwargs = Object.create(null);
      if (this.peek().t === "op" && this.peek().v === "(") {
        this.next();
        [args, kwargs] = this.parseCallArgs();
      }
      node = { t: "filter", name: nameTok.v, args, kwargs, e: node };
    }
    return node;
  }

  parseCallArgs() {
    // Assumes "(" already consumed; consumes up to and including ")".
    const args = [];
    const kwargs = Object.create(null);
    while (!(this.peek().t === "op" && this.peek().v === ")")) {
      if (this.peek().t === "name" && this.peekAt(1).t === "op" && this.peekAt(1).v === "=") {
        const key = this.next().v;
        this.next();
        kwargs[key] = this.parseCondExpr();
      } else {
        args.push(this.parseCondExpr());
      }
      if (this.peek().t === "op" && this.peek().v === ",") {
        this.next();
        continue;
      }
      break;
    }
    this.expectOp(")");
    return [args, kwargs];
  }

  parsePostfix() {
    let node = this.parsePrimary();
    for (;;) {
      const t = this.peek();
      if (t.t === "op" && t.v === ".") {
        this.next();
        const nameTok = this.next();
        if (nameTok.t !== "name") throw new TemplateError("Expected attribute name after '.'");
        node = { t: "getattr", obj: node, attr: nameTok.v };
      } else if (t.t === "op" && t.v === "[") {
        this.next();
        let a = null;
        let b = null;
        let c = null;
        let isSlice = false;
        if (!(this.peek().t === "op" && this.peek().v === ":")) a = this.parseCondExpr();
        if (this.peek().t === "op" && this.peek().v === ":") {
          isSlice = true;
          this.next();
          if (!(this.peek().t === "op" && (this.peek().v === ":" || this.peek().v === "]"))) b = this.parseCondExpr();
          if (this.peek().t === "op" && this.peek().v === ":") {
            this.next();
            if (!(this.peek().t === "op" && this.peek().v === "]")) c = this.parseCondExpr();
          }
        }
        this.expectOp("]");
        node = isSlice ? { t: "slice", obj: node, a, b, c } : { t: "index", obj: node, idx: a };
      } else if (t.t === "op" && t.v === "(") {
        this.next();
        const [args, kwargs] = this.parseCallArgs();
        node = { t: "call", fn: node, args, kwargs };
      } else {
        break;
      }
    }
    return node;
  }

  parsePrimary() {
    const t = this.next();
    if (t.t === "str" || t.t === "num") return { t: "lit", v: t.v };
    if (t.t === "name") {
      if (t.v === "true" || t.v === "True") return { t: "lit", v: true };
      if (t.v === "false" || t.v === "False") return { t: "lit", v: false };
      if (t.v === "none" || t.v === "None" || t.v === "null") return { t: "lit", v: null };
      return { t: "name", v: t.v };
    }
    if (t.t === "op" && t.v === "(") {
      const first = this.parseCondExpr();
      if (this.peek().t === "op" && this.peek().v === ",") {
        const items = [first];
        while (this.peek().t === "op" && this.peek().v === ",") {
          this.next();
          items.push(this.parseCondExpr());
        }
        this.expectOp(")");
        return { t: "list", items };
      }
      this.expectOp(")");
      return first;
    }
    if (t.t === "op" && t.v === "[") {
      const items = [];
      if (!(this.peek().t === "op" && this.peek().v === "]")) {
        items.push(this.parseCondExpr());
        while (this.peek().t === "op" && this.peek().v === ",") {
          this.next();
          items.push(this.parseCondExpr());
        }
      }
      this.expectOp("]");
      return { t: "list", items };
    }
    if (t.t === "op" && t.v === "{") {
      const entries = [];
      if (!(this.peek().t === "op" && this.peek().v === "}")) {
        for (;;) {
          const k = this.parseCondExpr();
          this.expectOp(":");
          const v = this.parseCondExpr();
          entries.push([k, v]);
          if (this.peek().t === "op" && this.peek().v === ",") {
            this.next();
            continue;
          }
          break;
        }
      }
      this.expectOp("}");
      return { t: "dict", entries };
    }
    throw new TemplateError("Unexpected token in expression");
  }
}

function parseExpr(src) {
  const parser = new ExprParser(src);
  const node = parser.parseCondExpr();
  if (parser.peek().t !== "eof") throw new TemplateError("Unexpected trailing tokens in expression");
  return node;
}

/* ============================ statement parser ============================ */

const NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

function parseTokens(tokens) {
  let pos = 0;
  const firstWord = (s) => s.split(/\s+/)[0];

  function parseUntil(stops) {
    const nodes = [];
    while (pos < tokens.length) {
      const tk = tokens[pos];
      if (tk.type === "text") {
        nodes.push({ t: "text", val: tk.val });
        pos++;
        continue;
      }
      if (tk.type === "var") {
        nodes.push({ t: "out", expr: parseExpr(tk.val) });
        pos++;
        continue;
      }
      const word = firstWord(tk.val);
      if (stops.includes(word)) return { nodes, stop: tk };
      pos++;
      if (word === "if") nodes.push(parseIf(tk));
      else if (word === "for") nodes.push(parseFor(tk));
      else if (word === "set") nodes.push(parseSet(tk));
      else throw new TemplateError(`Unknown statement '${word}'`);
    }
    return { nodes, stop: null };
  }

  function parseIf(tk) {
    const branches = [{ cond: parseExpr(tk.val.slice(2).trim()), body: null }];
    let res = parseUntil(["elif", "else", "endif"]);
    branches[0].body = res.nodes;
    while (res.stop && firstWord(res.stop.val) === "elif") {
      pos++;
      const cond = parseExpr(res.stop.val.slice(4).trim());
      res = parseUntil(["elif", "else", "endif"]);
      branches.push({ cond, body: res.nodes });
    }
    let elseBody = null;
    if (res.stop && firstWord(res.stop.val) === "else") {
      pos++;
      res = parseUntil(["endif"]);
      elseBody = res.nodes;
    }
    if (!res.stop) throw new TemplateError("Missing endif");
    pos++; // consume endif
    return { t: "if", branches, elseBody };
  }

  function parseFor(tk) {
    const m = /^for\s+([\s\S]+?)\s+in\s+([\s\S]+)$/.exec(tk.val);
    if (!m) throw new TemplateError("Malformed for statement");
    const targets = m[1].split(",").map((s) => s.trim());
    for (const target of targets) {
      if (!NAME_RE.test(target)) throw new TemplateError(`Invalid loop target '${target}'`);
    }
    const iter = parseExpr(m[2]);
    let res = parseUntil(["else", "endfor"]);
    const body = res.nodes;
    let elseBody = null;
    if (res.stop && firstWord(res.stop.val) === "else") {
      pos++;
      res = parseUntil(["endfor"]);
      elseBody = res.nodes;
    }
    if (!res.stop) throw new TemplateError("Missing endfor");
    pos++; // consume endfor
    return { t: "for", targets, iter, body, elseBody };
  }

  function parseSet(tk) {
    const m = /^set\s+([\s\S]+?)\s*=\s*([\s\S]+)$/.exec(tk.val);
    if (!m) throw new TemplateError("Malformed set statement");
    const target = m[1].trim();
    const expr = parseExpr(m[2]);
    const parts = target.split(".");
    for (const part of parts) {
      if (!NAME_RE.test(part)) throw new TemplateError(`Invalid set target '${target}'`);
    }
    if (parts.length === 1) return { t: "set", name: parts[0], expr };
    return { t: "setattr", path: parts, expr };
  }

  return parseUntil([]).nodes;
}

/* ============================ runtime helpers ============================ */

const NAMESPACES = new WeakSet();
const BLOCKED_ATTRS = new Set(["__proto__", "constructor", "prototype"]);

function makeNamespace(entries) {
  const obj = Object.create(null);
  for (const [k, v] of entries) obj[k] = v;
  NAMESPACES.add(obj);
  return obj;
}

class Scope {
  constructor(parent = null) {
    this.parent = parent;
    this.vars = Object.create(null);
  }
  lookup(name) {
    let s = this;
    while (s) {
      if (Object.prototype.hasOwnProperty.call(s.vars, name)) return s.vars[name];
      s = s.parent;
    }
    return undefined;
  }
  set(name, value) {
    this.vars[name] = value;
  }
}

function checkAttrKey(key) {
  if (typeof key !== "string") return;
  if (key.startsWith("_") || BLOCKED_ATTRS.has(key)) {
    throw new TemplateError(`access to attribute '${key}' is prohibited by the sandbox`);
  }
}

function getAttr(obj, attr) {
  checkAttrKey(attr);
  if (obj === undefined || obj === null) return undefined;
  const t = typeof obj;
  if (t === "object" || t === "function" || t === "string") {
    if (Object.prototype.hasOwnProperty.call(obj, attr)) return obj[attr];
  }
  return undefined;
}

function getIndex(obj, idx) {
  if (obj === undefined || obj === null) return undefined;
  if (typeof idx === "number") {
    if (typeof obj === "string" || Array.isArray(obj)) {
      let i = Math.trunc(idx);
      if (i < 0) i += obj.length;
      if (i < 0 || i >= obj.length) return undefined;
      return obj[i];
    }
    return undefined;
  }
  if (typeof idx === "string") {
    checkAttrKey(idx);
    const t = typeof obj;
    if ((t === "object" || t === "function") && Object.prototype.hasOwnProperty.call(obj, idx)) return obj[idx];
    return undefined;
  }
  return undefined;
}

// Python slicing semantics with negative indices and step.
function doSlice(obj, a, b, c) {
  const isStr = typeof obj === "string";
  if (!isStr && !Array.isArray(obj)) throw new TemplateError("Cannot slice a non-sequence value");
  const len = obj.length;
  const step = c === null || c === undefined ? 1 : Math.trunc(c);
  if (step === 0) throw new TemplateError("Slice step cannot be zero");
  let start;
  let stop;
  if (step > 0) {
    start = a === null || a === undefined ? 0 : a < 0 ? Math.max(a + len, 0) : Math.min(a, len);
    stop = b === null || b === undefined ? len : b < 0 ? Math.max(b + len, 0) : Math.min(b, len);
  } else {
    start = a === null || a === undefined ? len - 1 : a < 0 ? Math.max(a + len, -1) : Math.min(a, len - 1);
    stop = b === null || b === undefined ? -1 : b < 0 ? Math.max(b + len, -1) : Math.min(b, len - 1);
  }
  const out = [];
  if (step > 0) for (let i = start; i < stop; i += step) out.push(obj[i]);
  else for (let i = start; i > stop; i += step) out.push(obj[i]);
  return isStr ? out.join("") : out;
}

// Python truthiness: false/none/undefined/0/""/[]/{} are falsy.
function truthy(v) {
  if (v === undefined || v === null || v === false) return false;
  if (typeof v === "number") return v !== 0 && !Number.isNaN(v);
  if (typeof v === "string") return v.length > 0;
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "object") return Object.keys(v).length > 0;
  return true;
}

function deepEqual(a, b) {
  if (a === b) return true;
  if (a === null || b === null || a === undefined || b === undefined) return false;
  if (typeof a !== typeof b) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((x, i) => deepEqual(x, b[i]));
  }
  if (typeof a === "object") {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    return ka.every((k) => Object.prototype.hasOwnProperty.call(b, k) && deepEqual(a[k], b[k]));
  }
  return false;
}

function pyStr(v) {
  if (v === undefined) return "";
  if (v === null) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "bigint") return String(v);
  if (Array.isArray(v)) return `[${v.map(pyRepr).join(", ")}]`;
  if (typeof v === "object") {
    return `{${Object.keys(v)
      .map((k) => `${pyRepr(k)}: ${pyRepr(v[k])}`)
      .join(", ")}}`;
  }
  return ""; // functions and other exotics render as undefined
}

function pyRepr(v) {
  if (typeof v === "string") return `'${v.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
  return pyStr(v);
}

function contains(container, item) {
  if (typeof container === "string") {
    if (typeof item !== "string") throw new TemplateError("'in <string>' requires a string operand");
    return container.includes(item);
  }
  if (Array.isArray(container)) return container.some((x) => deepEqual(x, item));
  if (container && typeof container === "object") {
    if (typeof item !== "string") return false;
    return Object.prototype.hasOwnProperty.call(container, item);
  }
  throw new TemplateError("argument of 'in' is not iterable");
}

function sortKeysDeep(v) {
  if (Array.isArray(v)) return v.map(sortKeysDeep);
  if (v && typeof v === "object") {
    const o = Object.create(null);
    for (const k of Object.keys(v).sort()) o[k] = sortKeysDeep(v[k]);
    return o;
  }
  return v;
}

/* ============================ filters ============================ */

function applyFilter(name, v, args, kwargs) {
  switch (name) {
    case "trim":
      return pyStr(v).trim();
    case "lower":
      return pyStr(v).toLowerCase();
    case "upper":
      return pyStr(v).toUpperCase();
    case "capitalize": {
      const s = pyStr(v).toLowerCase();
      return s.length ? s[0].toUpperCase() + s.slice(1) : s;
    }
    case "string":
      return pyStr(v);
    case "length":
    case "count":
      if (typeof v === "string" || Array.isArray(v)) return v.length;
      if (v && typeof v === "object") return Object.keys(v).length;
      throw new TemplateError("object has no length");
    case "list":
      if (Array.isArray(v)) return v.slice();
      if (typeof v === "string") return [...v];
      if (v && typeof v === "object") return Object.keys(v);
      throw new TemplateError("value is not iterable");
    case "first":
      if (typeof v === "string" || Array.isArray(v)) return v.length ? v[0] : undefined;
      throw new TemplateError("value is not a sequence");
    case "last":
      if (typeof v === "string" || Array.isArray(v)) return v.length ? v[v.length - 1] : undefined;
      throw new TemplateError("value is not a sequence");
    case "join": {
      if (!Array.isArray(v)) throw new TemplateError("join expects a sequence");
      const sep = args.length ? pyStr(args[0]) : "";
      return v.map((x) => (typeof x === "string" ? x : pyStr(x))).join(sep);
    }
    case "replace": {
      if (args.length < 2) throw new TemplateError("replace expects old and new values");
      return pyStr(v).split(pyStr(args[0])).join(pyStr(args[1]));
    }
    case "default":
    case "d": {
      const def = args.length ? args[0] : "";
      const useBool =
        kwargs.boolean !== undefined ? truthy(kwargs.boolean) : args.length > 1 ? truthy(args[1]) : false;
      if (v === undefined) return def;
      if (useBool && !truthy(v)) return def;
      return v;
    }
    case "tojson": {
      const indent = kwargs.indent !== undefined ? kwargs.indent : args.length ? args[0] : null;
      const sortKeys = kwargs.sort_keys !== undefined ? truthy(kwargs.sort_keys) : false;
      const val = sortKeys ? sortKeysDeep(v) : v;
      const ind = indent === null || indent === undefined ? 0 : indent;
      return JSON.stringify(val === undefined ? null : val, null, ind);
    }
    default:
      throw new TemplateError(`No filter named '${name}'`);
  }
}

/* ============================ expression evaluation ============================ */

function evalExpr(node, scope, st) {
  st.steps++;
  if (st.steps > st.maxSteps) throw new TemplateError(`maximum execution steps (${st.maxSteps}) exceeded`);
  switch (node.t) {
    case "lit":
      return node.v;
    case "undef":
      return undefined;
    case "name":
      return scope.lookup(node.v);
    case "list":
      return node.items.map((it) => evalExpr(it, scope, st));
    case "dict": {
      const o = Object.create(null);
      for (const [ke, ve] of node.entries) {
        const k = evalExpr(ke, scope, st);
        const key = typeof k === "string" ? k : pyStr(k);
        checkAttrKey(key);
        o[key] = evalExpr(ve, scope, st);
      }
      return o;
    }
    case "getattr":
      return getAttr(evalExpr(node.obj, scope, st), node.attr);
    case "index":
      return getIndex(evalExpr(node.obj, scope, st), evalExpr(node.idx, scope, st));
    case "slice":
      return doSlice(
        evalExpr(node.obj, scope, st),
        node.a ? evalExpr(node.a, scope, st) : null,
        node.b ? evalExpr(node.b, scope, st) : null,
        node.c ? evalExpr(node.c, scope, st) : null,
      );
    case "call":
      return evalCall(node, scope, st);
    case "unary": {
      const v = evalExpr(node.e, scope, st);
      if (typeof v !== "number") throw new TemplateError(`bad operand type for unary '${node.op}'`);
      return node.op === "-" ? -v : v;
    }
    case "not":
      return !truthy(evalExpr(node.e, scope, st));
    case "and": {
      const l = evalExpr(node.l, scope, st);
      return truthy(l) ? evalExpr(node.r, scope, st) : l;
    }
    case "or": {
      const l = evalExpr(node.l, scope, st);
      return truthy(l) ? l : evalExpr(node.r, scope, st);
    }
    case "cond":
      return truthy(evalExpr(node.cond, scope, st)) ? evalExpr(node.then, scope, st) : evalExpr(node.else, scope, st);
    case "cmp":
      return evalCmp(node, scope, st);
    case "istest":
      return evalIsTest(node, scope, st);
    case "bin":
      return evalBin(node, scope, st);
    case "filter": {
      const v = evalExpr(node.e, scope, st);
      const args = node.args.map((a) => evalExpr(a, scope, st));
      const kwargs = Object.create(null);
      for (const k of Object.keys(node.kwargs)) kwargs[k] = evalExpr(node.kwargs[k], scope, st);
      return applyFilter(node.name, v, args, kwargs);
    }
    default:
      throw new TemplateError(`Unknown expression node '${node.t}'`);
  }
}

function evalCall(node, scope, st) {
  const args = node.args.map((a) => evalExpr(a, scope, st));
  const kwargs = Object.create(null);
  for (const k of Object.keys(node.kwargs)) kwargs[k] = evalExpr(node.kwargs[k], scope, st);
  if (node.fn.t === "name" && scope.lookup(node.fn.v) === undefined) {
    if (node.fn.v === "namespace") return makeNamespace(Object.entries(kwargs));
    if (node.fn.v === "range") {
      let start = 0;
      let stop = 0;
      let step = 1;
      if (args.length === 1) stop = args[0];
      else if (args.length >= 2) {
        start = args[0];
        stop = args[1];
        step = args.length >= 3 ? args[2] : 1;
      }
      if (typeof start !== "number" || typeof stop !== "number" || typeof step !== "number") {
        throw new TemplateError("range() expects numeric arguments");
      }
      if (step === 0) throw new TemplateError("range() step cannot be zero");
      const out = [];
      if (step > 0) for (let i = start; i < stop; i += step) out.push(i);
      else for (let i = start; i > stop; i += step) out.push(i);
      return out;
    }
  }
  const fn = evalExpr(node.fn, scope, st);
  if (typeof fn !== "function") throw new TemplateError("value is not callable");
  return fn(...args);
}

function evalCmp(node, scope, st) {
  const l = evalExpr(node.l, scope, st);
  const r = evalExpr(node.r, scope, st);
  switch (node.op) {
    case "==":
      return deepEqual(l, r);
    case "!=":
      return !deepEqual(l, r);
    case "<":
    case "<=":
    case ">":
    case ">=": {
      const ok =
        (typeof l === "number" && typeof r === "number") || (typeof l === "string" && typeof r === "string");
      if (!ok) throw new TemplateError(`'${node.op}' not supported between these operand types`);
      if (node.op === "<") return l < r;
      if (node.op === "<=") return l <= r;
      if (node.op === ">") return l > r;
      return l >= r;
    }
    case "in":
      return contains(r, l);
    case "not in":
      return !contains(r, l);
    default:
      throw new TemplateError(`Unknown comparison operator '${node.op}'`);
  }
}

function evalIsTest(node, scope, st) {
  const v = evalExpr(node.l, scope, st);
  let res;
  switch (node.name) {
    case "defined":
      res = v !== undefined;
      break;
    case "undefined":
      res = v === undefined;
      break;
    case "none":
      res = v === null;
      break;
    case "string":
      res = typeof v === "string";
      break;
    case "mapping":
      res = v !== null && typeof v === "object" && !Array.isArray(v);
      break;
    case "sequence":
      res = typeof v === "string" || Array.isArray(v);
      break;
    case "number":
      res = typeof v === "number";
      break;
    case "boolean":
      res = typeof v === "boolean";
      break;
    case "true":
      res = v === true;
      break;
    case "false":
      res = v === false;
      break;
    case "iterable":
      res = typeof v === "string" || Array.isArray(v) || (v !== null && typeof v === "object");
      break;
    default:
      throw new TemplateError(`No test named '${node.name}'`);
  }
  return node.neg ? !res : res;
}

function evalBin(node, scope, st) {
  const op = node.op;
  if (op === "~") return pyStr(evalExpr(node.l, scope, st)) + pyStr(evalExpr(node.r, scope, st));
  const l = evalExpr(node.l, scope, st);
  const r = evalExpr(node.r, scope, st);
  const bothNum = typeof l === "number" && typeof r === "number";
  switch (op) {
    case "+":
      if (typeof l === "string" && typeof r === "string") return l + r;
      if (Array.isArray(l) && Array.isArray(r)) return l.concat(r);
      if (bothNum) return l + r;
      throw new TemplateError("unsupported operand type(s) for +");
    case "-":
      if (bothNum) return l - r;
      throw new TemplateError("unsupported operand type(s) for -");
    case "*":
      if (bothNum) return l * r;
      if (typeof l === "string" && typeof r === "number") return l.repeat(Math.max(0, Math.trunc(r)));
      if (typeof l === "number" && typeof r === "string") return r.repeat(Math.max(0, Math.trunc(l)));
      if (Array.isArray(l) && typeof r === "number") {
        const out = [];
        for (let i = 0; i < Math.trunc(r); i++) out.push(...l);
        return out;
      }
      if (typeof l === "number" && Array.isArray(r)) {
        const out = [];
        for (let i = 0; i < Math.trunc(l); i++) out.push(...r);
        return out;
      }
      throw new TemplateError("unsupported operand type(s) for *");
    case "/":
      if (bothNum) {
        if (r === 0) throw new TemplateError("division by zero");
        return l / r;
      }
      throw new TemplateError("unsupported operand type(s) for /");
    case "//":
      if (bothNum) {
        if (r === 0) throw new TemplateError("integer division by zero");
        return Math.floor(l / r);
      }
      throw new TemplateError("unsupported operand type(s) for //");
    case "%":
      if (bothNum) {
        if (r === 0) throw new TemplateError("modulo by zero");
        return ((l % r) + r) % r; // Python sign-of-divisor modulo
      }
      throw new TemplateError("unsupported operand type(s) for %");
    case "**":
      if (bothNum) return Math.pow(l, r);
      throw new TemplateError("unsupported operand type(s) for **");
    default:
      throw new TemplateError(`Unknown operator '${op}'`);
  }
}

/* ============================ statement execution ============================ */

function execNodes(nodes, scope, st, out) {
  st.depth++;
  if (st.depth > st.maxDepth) throw new TemplateError(`maximum template nesting depth (${st.maxDepth}) exceeded`);
  try {
    for (const n of nodes) {
      st.steps++;
      if (st.steps > st.maxSteps) throw new TemplateError(`maximum execution steps (${st.maxSteps}) exceeded`);
      execNode(n, scope, st, out);
    }
  } finally {
    st.depth--;
  }
}

function execNode(n, scope, st, out) {
  switch (n.t) {
    case "text":
      out.push(n.val);
      break;
    case "out":
      out.push(pyStr(evalExpr(n.expr, scope, st)));
      break;
    case "if":
      for (const br of n.branches) {
        if (truthy(evalExpr(br.cond, scope, st))) {
          execNodes(br.body, scope, st, out); // if shares the current scope
          return;
        }
      }
      if (n.elseBody) execNodes(n.elseBody, scope, st, out);
      break;
    case "set":
      scope.set(n.name, evalExpr(n.expr, scope, st));
      break;
    case "setattr": {
      const path = n.path;
      let obj = scope.lookup(path[0]);
      for (let i = 1; i < path.length - 1; i++) obj = getAttr(obj, path[i]);
      if (!obj || (typeof obj !== "object" && typeof obj !== "function") || !NAMESPACES.has(obj)) {
        throw new TemplateError(`cannot assign attribute '${path[path.length - 1]}' on non-namespace object`);
      }
      const key = path[path.length - 1];
      checkAttrKey(key);
      obj[key] = evalExpr(n.expr, scope, st);
      break;
    }
    case "for": {
      const iterVal = evalExpr(n.iter, scope, st);
      let items;
      if (Array.isArray(iterVal)) items = iterVal;
      else if (typeof iterVal === "string") items = [...iterVal];
      else if (iterVal && typeof iterVal === "object") items = Object.keys(iterVal);
      else throw new TemplateError("value is not iterable");
      if (items.length === 0) {
        if (n.elseBody) execNodes(n.elseBody, scope, st, out);
        break;
      }
      const len = items.length;
      for (let i = 0; i < len; i++) {
        st.steps++;
        if (st.steps > st.maxSteps) throw new TemplateError(`maximum execution steps (${st.maxSteps}) exceeded`);
        const loopScope = new Scope(scope); // fresh scope per iteration
        if (n.targets.length === 1) {
          loopScope.set(n.targets[0], items[i]);
        } else {
          const it = items[i];
          const arr = Array.isArray(it) ? it : typeof it === "string" ? [...it] : null;
          if (!arr || arr.length !== n.targets.length) {
            throw new TemplateError("cannot unpack non-sequence or length-mismatched value in for loop");
          }
          n.targets.forEach((target, j) => loopScope.set(target, arr[j]));
        }
        loopScope.set("loop", {
          index: i + 1,
          index0: i,
          revindex: len - i,
          revindex0: len - i - 1,
          first: i === 0,
          last: i === len - 1,
          length: len,
        });
        execNodes(n.body, loopScope, st, out);
      }
      break;
    }
    default:
      throw new TemplateError(`Unknown node '${n.t}'`);
  }
}

/* ============================ public API ============================ */

export function renderChatTemplate(template, context = {}, options = {}) {
  if (typeof template !== "string") throw new TemplateError("Template must be a string");
  if (context === null || typeof context !== "object") throw new TemplateError("Context must be an object");
  const opts = options && typeof options === "object" ? options : {};
  try {
    const tokens = tokenize(template, opts);
    const nodes = parseTokens(tokens);
    const scope = new Scope(null);
    for (const k of Object.keys(context)) scope.set(k, context[k]);
    const st = {
      steps: 0,
      depth: 0,
      maxSteps: Number.isInteger(opts.maxSteps) && opts.maxSteps > 0 ? opts.maxSteps : 10000,
      maxDepth: Number.isInteger(opts.maxDepth) && opts.maxDepth > 0 ? opts.maxDepth : 32,
    };
    const out = [];
    execNodes(nodes, scope, st, out);
    return out.join("");
  } catch (err) {
    if (err instanceof TemplateError) throw err;
    throw new TemplateError(err && err.message ? err.message : String(err));
  }
}
