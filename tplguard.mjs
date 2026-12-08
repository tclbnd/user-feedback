import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

/* =========================================================================
 * 0. 常量与基础工具
 * ========================================================================= */

const MAX_PAREN_DEPTH = 32;
const MAX_TPL_NEST = 100;
const MAX_EXPR_LEN = 2048;

// 严禁触碰的键名 / 根标识符（统一小写比较，忽略大小写）
const FORBIDDEN_KEYS = new Set([
  "__proto__", "prototype", "constructor",
  "__definegetter__", "__definesetter__",
  "__lookupgetter__", "__lookupsetter__",
  "tostring", "valueof", "hasownproperty",
  "eval", "function", "globalthis", "process", "require",
  "mainmodule", "window", "document",
]);

function isForbiddenKey(k) {
  return typeof k === "string" && FORBIDDEN_KEYS.has(k.toLowerCase());
}

function escapeHtml(s) {
  const str = String(s);
  const n = str.length;
  let special = -1;
  for (let i = 0; i < n; i++) {
    const c = str.charCodeAt(i);
    if (c === 38 || c === 60 || c === 62 || c === 34) { special = i; break; } // & < > "
  }
  if (special === -1) return str;
  let out = str.slice(0, special);
  for (let i = special; i < n; i++) {
    const c = str[i];
    if (c === "&") out += "&amp;";
    else if (c === "<") out += "&lt;";
    else if (c === ">") out += "&gt;";
    else if (c === '"') out += "&quot;";
    else out += c;
  }
  return out;
}

function escapeAttr(s) {
  const str = String(s);
  const n = str.length;
  let special = -1;
  for (let i = 0; i < n; i++) {
    const c = str.charCodeAt(i);
    if (c === 38 || c === 60 || c === 62 || c === 34 || c === 39) { special = i; break; } // & < > " '
  }
  if (special === -1) return str;
  let out = str.slice(0, special);
  for (let i = special; i < n; i++) {
    const c = str[i];
    if (c === "&") out += "&amp;";
    else if (c === "<") out += "&lt;";
    else if (c === ">") out += "&gt;";
    else if (c === '"') out += "&quot;";
    else if (c === "'") out += "&#39;";
    else out += c;
  }
  return out;
}

/* =========================================================================
 * 1. 表达式词法分析（手写 tokenizer，无正则回溯风险）
 * ========================================================================= */

const TT = {
  NUM: 1, STR: 2, ID: 3, OP: 4, LP: 5, RP: 6, LB: 7, RB: 8, DOT: 9, EOF: 10,
};

function tokenize(src) {
  const toks = [];
  const n = src.length;
  let i = 0;
  let depth = 0;
  while (i < n) {
    const c = src.charCodeAt(i);
    if (c === 32 || c === 9 || c === 10 || c === 13) { i++; continue; }
    // 数字字面量
    if (c >= 48 && c <= 57) {
      let j = i + 1;
      while (j < n) {
        const d = src.charCodeAt(j);
        if ((d >= 48 && d <= 57) || d === 46) j++;
        else break;
      }
      if (j < n && (src[j] === "e" || src[j] === "E")) {
        let k = j + 1;
        if (k < n && (src[k] === "+" || src[k] === "-")) k++;
        if (k < n && src.charCodeAt(k) >= 48 && src.charCodeAt(k) <= 57) {
          j = k + 1;
          while (j < n && src.charCodeAt(j) >= 48 && src.charCodeAt(j) <= 57) j++;
        }
      }
      toks.push({ t: TT.NUM, v: parseFloat(src.slice(i, j)) });
      i = j;
      continue;
    }
    // 字符串字面量（支持 \uXXXX / \xXX 及常见转义）
    if (c === 34 || c === 39) {
      const quote = src[i];
      let j = i + 1;
      let out = "";
      while (j < n && src[j] !== quote) {
        if (src[j] === "\\") {
          j++;
          if (j >= n) throw new Error("bad string escape");
          const e = src[j];
          if (e === "u") {
            out += String.fromCharCode(parseInt(src.slice(j + 1, j + 5), 16));
            j += 5;
          } else if (e === "x") {
            out += String.fromCharCode(parseInt(src.slice(j + 1, j + 3), 16));
            j += 3;
          } else {
            const map = {
              n: "\n", t: "\t", r: "\r", b: "\b", f: "\f", v: "\v",
              "0": "\0", "\\": "\\", "'": "'", '"': '"', "/": "/",
            };
            out += (e in map) ? map[e] : e;
            j++;
          }
        } else {
          out += src[j];
          j++;
        }
      }
      if (j >= n) throw new Error("unterminated string");
      toks.push({ t: TT.STR, v: out });
      i = j + 1;
      continue;
    }
    // 标识符
    if ((c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c === 95 || c === 36) {
      let j = i + 1;
      while (j < n) {
        const d = src.charCodeAt(j);
        if ((d >= 65 && d <= 90) || (d >= 97 && d <= 122) || (d >= 48 && d <= 57) || d === 95 || d === 36) j++;
        else break;
      }
      const name = src.slice(i, j);
      if (name === "true") toks.push({ t: TT.NUM, v: true });
      else if (name === "false") toks.push({ t: TT.NUM, v: false });
      else if (name === "null") toks.push({ t: TT.NUM, v: null });
      else toks.push({ t: TT.ID, v: name });
      i = j;
      continue;
    }
    if (c === 40) { if (++depth > MAX_PAREN_DEPTH) throw new Error("paren depth"); toks.push({ t: TT.LP }); i++; continue; }
    if (c === 41) { depth--; if (depth < 0) throw new Error("unbalanced paren"); toks.push({ t: TT.RP }); i++; continue; }
    if (c === 91) { if (++depth > MAX_PAREN_DEPTH) throw new Error("bracket depth"); toks.push({ t: TT.LB }); i++; continue; }
    if (c === 93) { depth--; if (depth < 0) throw new Error("unbalanced bracket"); toks.push({ t: TT.RB }); i++; continue; }
    if (c === 46) { toks.push({ t: TT.DOT }); i++; continue; }
    if (c === 61 || c === 33 || c === 38 || c === 124 || c === 43 || c === 45) {
      const three = src.slice(i, i + 3);
      if (three === "===" || three ==="!==") {
        toks.push({ t: TT.OP, v: three }); i += 3; continue;
      }
      const two = src.slice(i, i + 2);
      if (two === "==" || two === "!=" || two === "&&" || two === "||") {
        toks.push({ t: TT.OP, v: two }); i += 2; continue;
      }
      if (c === 33 || c === 43 || c === 45) { toks.push({ t: TT.OP, v: src[i] }); i++; continue; }
      throw new Error("unexpected operator");
    }
    throw new Error("unexpected char");
  }
  if (depth !== 0) throw new Error("unbalanced brackets");
  toks.push({ t: TT.EOF });
  return toks;
}

/* =========================================================================
 * 2. 递归下降语法分析（语法层即禁止函数调用）
 *    AST: lit / id / mem{o,p,dyn} / un{op,x} / bin{op,l,r}
 * ========================================================================= */

function parseExpression(src) {
  if (typeof src !== "string" || src.length === 0 || src.length > MAX_EXPR_LEN) throw new Error("bad expr");
  const toks = tokenize(src);
  let pos = 0;
  const peek = () => toks[pos];
  const next = () => toks[pos++];

  function parseOr() {
    let left = parseAnd();
    while (peek().t === TT.OP && peek().v === "||") { next(); left = { k: "bin", op: "||", l: left, r: parseAnd() }; }
    return left;
  }
  function parseAnd() {
    let left = parseEq();
    while (peek().t === TT.OP && peek().v === "&&") { next(); left = { k: "bin", op: "&&", l: left, r: parseEq() }; }
    return left;
  }
  function parseEq() {
    let left = parseAdd();
    while (peek().t === TT.OP && (peek().v === "==" || peek().v === "!=" || peek().v === "===" || peek().v === "!==")) {
      const op = next().v;
      left = { k: "bin", op, l: left, r: parseAdd() };
    }
    return left;
  }
  function parseAdd() {
    let left = parseUnary();
    while (peek().t === TT.OP && (peek().v === "+" || peek().v === "-")) {
      const op = next().v;
      left = { k: "bin", op, l: left, r: parseUnary() };
    }
    return left;
  }
  function parseUnary() {
    if (peek().t === TT.OP && (peek().v === "!" || peek().v === "-" || peek().v === "+")) {
      const op = next().v;
      return { k: "un", op, x: parseUnary() };
    }
    return parsePostfix();
  }
  function parsePostfix() {
    let node = parsePrimary();
    for (;;) {
      const tk = peek();
      if (tk.t === TT.DOT) {
        next();
        const name = next();
        if (name.t !== TT.ID) throw new Error("expected property name");
        node = { k: "mem", o: node, p: name.v, dyn: false };
      } else if (tk.t === TT.LB) {
        next();
        const idx = parseOr();
        if (peek().t !== TT.RB) throw new Error("expected ]");
        next();
        node = { k: "mem", o: node, p: idx, dyn: true };
      } else break;
    }
    return node;
  }
  function parsePrimary() {
    const tk = next();
    if (tk.t === TT.NUM) return { k: "lit", v: tk.v };
    if (tk.t === TT.STR) return { k: "lit", v: tk.v };
    if (tk.t === TT.ID) return { k: "id", name: tk.v };
    if (tk.t === TT.LP) {
      const inner = parseOr();
      if (peek().t !== TT.RP) throw new Error("expected )");
      next();
      return inner;
    }
    throw new Error("unexpected token");
  }

  const ast = parseOr();
  if (peek().t !== TT.EOF) throw new Error("trailing tokens");
  return ast;
}

/* =========================================================================
 * 3. 安全求值：仅自有属性；禁用键（含动态拼接结果）一律拦截；
 *    语法层不允许函数调用，运行时函数值同样不可触达
 * ========================================================================= */

class BlockedError extends Error {}

function getOwn(obj, key) {
  if (key === null || key === undefined) return undefined;
  const k = typeof key === "string" ? key : String(key);
  if (isForbiddenKey(k)) throw new BlockedError("forbidden key: " + k);
  if (obj === null || obj === undefined) return undefined;
  if (typeof obj !== "object" && typeof obj !== "function") return undefined;
  if (!Object.prototype.hasOwnProperty.call(obj, k)) return undefined; // 禁止沿原型链查找
  const v = obj[k];
  if (typeof v === "function") throw new BlockedError("function value");
  return v;
}

function truthy(v) {
  return !(v === false || v === null || v === undefined || v === "" || v === 0 || Number.isNaN(v));
}

function toNumber(v) {
  if (typeof v === "number") return v;
  if (v === null || v === undefined || v === "") return 0;
  if (typeof v === "boolean") return v ? 1 : 0;
  return Number(v);
}

function looseEq(a, b) {
  if (a === b) return true;
  if (a === null || b === null || a === undefined || b === undefined) {
    return (a === null || a === undefined) && (b === null || b === undefined);
  }
  if (typeof a === typeof b) return a === b;
  if (typeof a === "number" && typeof b === "string") return a === Number(b);
  if (typeof b === "number" && typeof a === "string") return Number(a) === b;
  if (typeof a === "boolean") return looseEq(toNumber(a), b);
  if (typeof b === "boolean") return looseEq(a, toNumber(b));
  return false;
}

function evalAst(node, scope) {
  switch (node.k) {
    case "lit":
      return node.v;
    case "id":
      if (isForbiddenKey(node.name)) throw new BlockedError("forbidden id: " + node.name);
      return Object.prototype.hasOwnProperty.call(scope, node.name) ? scope[node.name] : undefined;
    case "mem": {
      const base = evalAst(node.o, scope);
      const key = node.dyn ? evalAst(node.p, scope) : node.p;
      return getOwn(base, key);
    }
    case "un": {
      const v = evalAst(node.x, scope);
      if (node.op === "!") return !truthy(v);
      if (node.op === "-") return -toNumber(v);
      return toNumber(v);
    }
    case "bin": {
      const op = node.op;
      if (op === "&&") {
        const l = evalAst(node.l, scope);
        return truthy(l) ? evalAst(node.r, scope) : l;
      }
      if (op === "||") {
        const l = evalAst(node.l, scope);
        return truthy(l) ? l : evalAst(node.r, scope);
      }
      const l = evalAst(node.l, scope);
      const r = evalAst(node.r, scope);
      if (op === "+") {
        if (typeof l === "string" || typeof r === "string") return String(l ?? "") + String(r ?? "");
        return toNumber(l) + toNumber(r);
      }
      if (op === "-") return toNumber(l) - toNumber(r);
      if (op === "===") return l === r;
      if (op === "!==") return l !== r;
      if (op === "==") return looseEq(l, r);
      if (op === "!=") return !looseEq(l, r);
      throw new BlockedError("bad op");
    }
    default:
      throw new BlockedError("bad ast");
  }
}

function evalExprSafe(ast, scope, counters) {
  let v;
  try {
    v = evalAst(ast, scope);
  } catch (e) {
    counters.blockedExprs++; // 含 BlockedError（禁用键/函数值）
    return "";
  }
  if (v === null || v === undefined) return "";
  if (typeof v === "object" || typeof v === "function") { counters.blockedExprs++; return ""; }
  return v;
}

// 热路径：简单标识符/字面量/单层点号成员直接取值，跳过通用 AST 分发
function evalSimpleNode(ast, scope, counters) {
  if (ast.k === "lit") return ast.v === null || ast.v === undefined ? "" : ast.v;
  if (ast.k === "id") {
    if (isForbiddenKey(ast.name)) { counters.blockedExprs++; return ""; }
    const v = scope[ast.name];
    if (v === undefined || v === null) return "";
    if (typeof v === "object" || typeof v === "function") { counters.blockedExprs++; return ""; }
    return v;
  }
  if (ast.k === "mem" && !ast.dyn) {
    try {
      const base = evalAst(ast.o, scope);
      const v = getOwn(base, ast.p);
      if (v === null || v === undefined) return "";
      if (typeof v === "object" || typeof v === "function") { counters.blockedExprs++; return ""; }
      return v;
    } catch (e) {
      counters.blockedExprs++;
      return "";
    }
  }
  return evalExprSafe(ast, scope, counters);
}

function evalCondition(ast, scope, counters) {
  // 热路径：单标识符直接判断真值
  if (ast.k === "id") {
    if (isForbiddenKey(ast.name)) { counters.blockedExprs++; return false; }
    return truthy(scope[ast.name]);
  }
  if (ast.k === "lit") return truthy(ast.v);
  try {
    return truthy(evalAst(ast, scope));
  } catch (e) {
    counters.blockedExprs++;
    return false;
  }
}

/* =========================================================================
 * 4. 模板解析（AST + 表达式缓存；支持任意层嵌套 if/each）
 * ========================================================================= */

const exprCache = new Map();
const EXPR_CACHE_MAX = 256;

function getExprAst(src) {
  const cached = exprCache.get(src);
  if (cached !== undefined) return cached;
  let ast;
  try {
    ast = { ok: true, node: parseExpression(src) };
  } catch {
    ast = { ok: false };
  }
  if (exprCache.size >= EXPR_CACHE_MAX) exprCache.clear();
  exprCache.set(src, ast);
  return ast;
}

const tplCache = new Map();
const TPL_CACHE_MAX = 64;

/* 占位符感知流式净化器：
 * 把 {{...}} 视为不透明占位标记，在完整模板流上做 HTML 上下文净化，
 * 因此标签即使被插值切分（<a href="{{u}}">）也能正确识别与处理。
 * 返回 { clean, blockedContexts }，clean 中插值定界符原样保留。
 */
function sanitizeTemplate(tpl) {
  const counters = { blockedContexts: 0 };
  const out = [];
  const n = tpl.length;
  let i = 0;
  // 跳过长度为 end-start 的插值占位，原样输出
  const copyPlaceholder = (start, end) => out.push(tpl.slice(start, end));

  while (i < n) {
    const lt = tpl.indexOf("<", i);
    if (lt === -1) { out.push(tpl.slice(i)); break; }
    if (lt > i) out.push(tpl.slice(i, lt));

    // HTML 注释（含 --!>）
    if (tpl.charCodeAt(lt + 1) === 33 && tpl.charCodeAt(lt + 2) === 45 && tpl.charCodeAt(lt + 3) === 45) {
      const endNormal = tpl.indexOf("-->", lt + 4);
      const endBang = tpl.indexOf("--!>", lt + 4);
      let end = -1;
      if (endNormal === -1) end = endBang;
      else if (endBang === -1) end = endNormal;
      else end = Math.min(endNormal, endBang);
      counters.blockedContexts++;
      if (end === -1) break;
      i = end + (tpl.charCodeAt(end + 2) === 33 ? 4 : 3);
      continue;
    }

    const gt = findTagEndPlaceholder(tpl, lt + 1);
    if (gt === -1) { out.push(tpl.slice(lt)); break; } // 残缺标签按文本输出
    const tagBody = tpl.slice(lt + 1, gt);
    i = gt + 1;

    if (tagBody.length === 0) { out.push(tpl.slice(lt, gt + 1)); continue; }
    const first = tagBody.charCodeAt(0);
    if (!((first >= 97 && first <= 122) || (first >= 65 && first <= 90) || first === 47 || first === 33)) {
      out.push(tpl.slice(lt, gt + 1));
      continue;
    }
    if (first === 33) { counters.blockedContexts++; continue; }

    const isClose = first === 47;
    const head = isClose ? tagBody.slice(1) : tagBody;
    const nameMatch = TAG_NAME_RE.exec(head.trimStart());
    if (!nameMatch) { out.push(tpl.slice(lt, gt + 1)); continue; }
    const tagName = nameMatch[0].toLowerCase();

    if (isClose) {
      if (DANGEROUS_RAW.has(tagName) || DANGEROUS_NESTED.has(tagName)) counters.blockedContexts++;
      else out.push("</" + tagName + ">");
      continue;
    }

    if (DANGEROUS_RAW.has(tagName)) {
      // 移除到对应闭合标签；缺失时仅移除开标签本身
      const closeRe = closeTagRe(tagName);
      closeRe.lastIndex = i;
      const cm = closeRe.exec(tpl);
      counters.blockedContexts++;
      i = cm ? cm.index + cm[0].length : i;
      continue;
    }
    if (DANGEROUS_NESTED.has(tagName)) {
      i = skipNestedPlaceholder(tpl, i, tagName, counters);
      counters.blockedContexts++;
      continue;
    }

    // 普通元素：净化属性（保留属性值内的插值占位）
    const attrSeg = head.slice(nameMatch[0].length);
    const keptAttrs = sanitizeAttrSegment(attrSeg, counters);
    out.push("<" + tagName + keptAttrs + ">");
  }
  return { clean: out.join(""), blockedContexts: counters.blockedContexts };
}

// 找标签结束 >，跳过 {{...}} 占位与引号内容
function findTagEndPlaceholder(tpl, from) {
  let q = null;
  const n = tpl.length;
  let i = from;
  while (i < n) {
    const c = tpl[i];
    if (c === "{" && tpl[i + 1] === "{") {
      const e = tpl.indexOf("}}", i + 2);
      i = e === -1 ? n : e + 2;
      continue;
    }
    if (q) { if (c === q) q = null; i++; continue; }
    if (c === '"' || c === "'") { q = c; i++; continue; }
    if (c === ">") return i;
    i++;
  }
  return -1;
}

function skipNestedPlaceholder(tpl, from, tagName, counters) {
  const openRe = new RegExp("<" + tagName + "(?:\\s|>)", "ig");
  const closeRe = new RegExp("</" + tagName + "\\s*>", "ig");
  let depth = 1;
  let cursor = from;
  while (depth > 0) {
    openRe.lastIndex = cursor;
    closeRe.lastIndex = cursor;
    const om = openRe.exec(tpl);
    const cm = closeRe.exec(tpl);
    if (!cm) return tpl.length;
    if (om && om.index < cm.index) { depth++; cursor = om.index + om[0].length; }
    else { depth--; cursor = cm.index + cm[0].length; counters.blockedContexts++; }
  }
  return cursor;
}

// 净化开标签内属性段；属性值中的 {{...}} 原样保留
function sanitizeAttrSegment(seg, counters) {
  // 先用占位符替换插值，避免属性解析受花括号干扰
  const ph = [];
  const masked = seg.replace(/\{\{[^{}]*\}\}/g, (m) => { ph.push(m); return "\x00" + (ph.length - 1) + "\x00"; });
  const attrs = parseAttrs(masked);
  const seen = new Set();
  let piece = "";
  for (const a of attrs) {
    const lower = a.lower;
    if (lower.charCodeAt(0) === 111 && lower.charCodeAt(1) === 110) { counters.blockedContexts++; continue; }
    if (BLOCKED_ATTRS.has(lower)) { counters.blockedContexts++; continue; }
    if (seen.has(lower)) { counters.blockedContexts++; continue; }
    seen.add(lower);
    // 还原占位；静态 URL 属性做协议校验（含占位的动态值留给渲染期）
    const value = a.value.replace(/\x00(\d+)\x00/g, (_, idx) => ph[Number(idx)]);
    if ((lower === "href" || lower === "src") && value.indexOf("{{") === -1 && !isSafeUrl(value)) {
      counters.blockedContexts++;
      continue;
    }
    piece += " " + a.name + '="' + value + '"';
  }
  return piece;
}

// 节点类型：
//  t 静态文本（解析期已净化） | i 文本插值 | ia 属性插值（url=true 时做协议校验）
//  if 条件块 | each 循环块
function parseTemplate(tpl) {
  const cached = tplCache.get(tpl);
  if (cached !== undefined) return cached;
  // 整模板一次流式净化（占位符不透明），静态结构风险在此全部拦截
  const { clean, blockedContexts } = sanitizeTemplate(String(tpl));
  const root = [];
  const stack = [{ children: root }];
  let cursor = 0;
  const n = clean.length;

  const pushText = (v) => {
    if (v !== "") stack[stack.length - 1].children.push({ k: "t", v });
  };

  while (cursor < n) {
    const start = clean.indexOf("{{", cursor);
    if (start === -1) { pushText(clean.slice(cursor)); break; }
    pushText(clean.slice(cursor, start));
    const end = clean.indexOf("}}", start + 2);
    if (end === -1) { pushText(clean.slice(start)); break; }
    const inner = clean.slice(start + 2, end);
    cursor = end + 2;
    let cm;
    if ((cm = /^#if\s+([\s\S]+)$/.exec(inner))) {
      const parsed = getExprAst(cm[1].trim());
      const node = { k: "if", ok: parsed.ok, ast: parsed.node, children: [] };
      stack[stack.length - 1].children.push(node);
      if (stack.length < MAX_TPL_NEST) stack.push(node);
    } else if ((cm = /^#each\s+([\s\S]+)$/.exec(inner))) {
      const parsed = getExprAst(cm[1].trim());
      const node = { k: "each", ok: parsed.ok, ast: parsed.node, children: [] };
      stack[stack.length - 1].children.push(node);
      if (stack.length < MAX_TPL_NEST) stack.push(node);
    } else if (inner.trim() === "/if" || inner.trim() === "/each") {
      if (stack.length > 1) stack.pop();
    } else {
      const parsed = getExprAst(inner.trim());
      // 在净化后的模板上判断属性上下文（标签已完整，可正确识别跨插值标签）
      const before = clean.slice(0, start);
      const lastLt = before.lastIndexOf("<");
      const lastGt = before.lastIndexOf(">");
      let inAttr = false;
      let isUrl = false;
      let attrName = "";
      let quote = '"';
      if (lastLt > lastGt) {
        const after = clean.slice(cursor);
        if (/^["']\s*>/.test(after)) {
          inAttr = true;
          const eqMatch = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(["']?)\s*$/.exec(before.slice(lastLt + 1));
          if (eqMatch) {
            attrName = eqMatch[1];
            quote = eqMatch[2] || '"';
            const an = attrName.toLowerCase();
            isUrl = an === "href" || an === "src";
          }
        }
      }
      if (inAttr) {
        const children = stack[stack.length - 1].children;
        const suffix = " " + attrName + "=" + quote;
        // 回退静态文本中已输出的属性起始片段，渲染期整条重建
        for (let k = children.length - 1; k >= 0; k--) {
          const c = children[k];
          if (c.k === "t" && c.v.endsWith(suffix)) { c.v = c.v.slice(0, c.v.length - suffix.length); break; }
        }
        children.push({ k: "ia", ok: parsed.ok, ast: parsed.node, url: isUrl, name: attrName, quote });
        // 吞掉值后的闭合引号，避免作为静态文本残留导致重复引号
        if (clean[cursor] === quote) cursor++;
      } else {
        stack[stack.length - 1].children.push({ k: "i", ok: parsed.ok, ast: parsed.node });
      }
    }
  }
  root.ctxBlocks = blockedContexts;
  const code = compileNodes(root);
  root.code = code;
  if (tplCache.size >= TPL_CACHE_MAX) tplCache.clear();
  tplCache.set(tpl, root);
  return root;
}

/* 操作码（扁平数值数组，解释器单循环执行，消除递归与对象节点分发）：
 * 0 TEXT, idx                  静态文本
 * 1 INTERP, astIdx             通用文本插值（HTML 转义）
 * 8 INTERP_ID, nameIdx         单标识符文本插值快速路径
 * 2 ATTR, astIdx, urlFlag, nameIdx, quoteIdx      通用属性插值
 * 9 ATTR_ID, nameIdx(变量), urlFlag, attrNameIdx, quoteIdx  单标识符属性快速路径
 * 3 IF, astIdx, endAddr        条件假则跳 endAddr
 * 10 IF_ID, nameIdx, endAddr   单标识符条件快速路径
 * 4 END                        IF 结束占位
 * 5 EACH, astIdx, endAddr      非数组/结束跳 endAddr
 * 6 LOOP, bodyAddr             回到 EACH 取下一项
 * 7 EACHEND                    EACH 结束
 * 常量（文本/AST/名称）存入 consts，指令存索引
 */
function compileNodes(nodes) {
  const ops = [];
  const consts = [];
  const cindex = (v) => { const i = consts.length; consts.push(v); return i; };
  const isId = (n) => n && n.ok && n.ast && n.ast.k === "id";
  const isBlockedId = (n) => isId(n) && isForbiddenKey(n.ast.name);

  function walk(list) {
    for (const node of list) {
      if (node.k === "t") {
        ops.push(0, cindex(node.v));
      } else if (node.k === "i") {
        if (isId(node) && !isBlockedId(node)) ops.push(8, cindex(node.ast.name));
        else ops.push(1, cindex({ ok: node.ok, ast: node.ast }));
      } else if (node.k === "ia") {
        if (isId(node) && !isBlockedId(node)) {
          ops.push(9, cindex(node.ast.name), node.url ? 1 : 0, cindex(node.name), cindex(node.quote));
        } else {
          ops.push(2, cindex({ ok: node.ok, ast: node.ast }), node.url ? 1 : 0,
            cindex(node.name), cindex(node.quote));
        }
      } else if (node.k === "if") {
        if (isId(node) && !isBlockedId(node)) {
          ops.push(10, cindex(node.ast.name), -1);
          const ifPos = ops.length - 1;
          walk(node.children);
          ops.push(4);
          ops[ifPos] = ops.length;
        } else {
          const testIdx = cindex({ ok: node.ok, ast: node.ast });
          ops.push(3, testIdx, -1); // 占位 endAddr
          const ifPos = ops.length - 1;
          walk(node.children);
          ops.push(4);
          ops[ifPos] = ops.length; // IF 假跳转目标
        }
      } else if (node.k === "each") {
        const testIdx = cindex({ ok: node.ok, ast: node.ast });
        ops.push(5, testIdx, -1); // 占位 endAddr
        const eachPos = ops.length - 1;
        const bodyAddr = ops.length;
        walk(node.children);
        ops.push(6, bodyAddr);
        ops.push(7);
        ops[eachPos] = ops.length; // EACH 结束目标
      }
    }
  }
  walk(nodes);
  return { ops, consts };
}

// 极快 URL 快判：仅规范 http(s) 绝对地址且无任何特殊字符时返回 true；
// 其余情况（相对路径、mailto、实体、控制字符、反斜杠等）返回 false 走完整校验
function urlFastOk(val) {
  if (typeof val !== "string" || val.length < 8) return false;
  const c0 = val.charCodeAt(0);
  if (c0 !== 104 && c0 !== 72) return false; // h/H
  let prefixLen = 0;
  if (startsWithCi(val, "https://")) prefixLen = 8;
  else if (startsWithCi(val, "http://")) prefixLen = 7;
  else return false;
  for (let i = prefixLen; i < val.length; i++) {
    const c = val.charCodeAt(i);
    if (c <= 0x20 || c === 0x7f || c === 38 || c === 92 || c === 34 || c === 39 || c === 60 || c === 62) return false;
  }
  return true;
}

function runCode(code, rootScope, counters) {
  const ops = code.ops;
  const consts = code.consts;
  const out = [];
  const scopeStack = [rootScope];
  const eachStates = []; // {arr, idx, bodyAddr, endAddr, childScope, prevKeys}
  let ip = 0;
  const len = ops.length;
  let scope = rootScope;

  while (ip < len) {
    const op = ops[ip++];
    if (op === 0) {
      out.push(consts[ops[ip++]]);
    } else if (op === 8) {
      // 单标识符文本插值
      const v = scope[consts[ops[ip++]]];
      if (v === undefined || v === null) continue;
      if (typeof v === "object" || typeof v === "function") { counters.blockedExprs++; continue; }
      out.push(escapeHtml(v));
    } else if (op === 1) {
      const c = consts[ops[ip++]];
      if (!c.ok) { counters.blockedExprs++; continue; }
      out.push(escapeHtml(evalSimpleNode(c.ast, scope, counters)));
    } else if (op === 9) {
      // 单标识符属性插值
      const varName = consts[ops[ip++]];
      const urlFlag = ops[ip++];
      const attrName = consts[ops[ip++]];
      const quote = consts[ops[ip++]];
      const v = scope[varName];
      let val = "";
      if (v !== undefined && v !== null) {
        if (typeof v === "object" || typeof v === "function") { counters.blockedExprs++; continue; }
        val = v;
      }
      if (urlFlag && !urlFastOk(val) && !isSafeUrl(val)) { counters.blockedContexts++; continue; }
      out.push(" " + attrName + "=" + quote + escapeAttr(val) + quote);
    } else if (op === 2) {
      const c = consts[ops[ip++]];
      const urlFlag = ops[ip++];
      const name = consts[ops[ip++]];
      const quote = consts[ops[ip++]];
      if (!c.ok) { counters.blockedExprs++; continue; }
      const val = evalSimpleNode(c.ast, scope, counters);
      if (urlFlag && !urlFastOk(val) && !isSafeUrl(val)) { counters.blockedContexts++; continue; }
      out.push(" " + name + "=" + quote + escapeAttr(val) + quote);
    } else if (op === 10) {
      const name = consts[ops[ip++]];
      const endAddr = ops[ip++];
      const v = scope[name];
      const take = !(v === false || v === null || v === undefined || v === "" || v === 0 || Number.isNaN(v));
      if (!take) ip = endAddr;
    } else if (op === 3) {
      const c = consts[ops[ip++]];
      const endAddr = ops[ip++];
      let take;
      if (!c.ok) { counters.blockedExprs++; take = false; }
      else take = evalCondition(c.ast, scope, counters);
      if (!take) ip = endAddr;
    } else if (op === 4) {
      // 顺序执行无需动作
    } else if (op === 5) {
      const c = consts[ops[ip++]];
      const endAddr = ops[ip++];
      const bodyAddr = ip;
      let arr;
      if (!c.ok) { counters.blockedExprs++; ip = endAddr; continue; }
      try {
        arr = evalAst(c.ast, scope);
      } catch (e) {
        counters.blockedExprs++;
        ip = endAddr;
        continue;
      }
      if (!Array.isArray(arr)) { ip = endAddr; continue; }
      eachStates.push({ arr, idx: 0, bodyAddr, endAddr, childScope: {}, cachedKeys: null });
      ip = bodyAddr;
      const st = eachStates[eachStates.length - 1];
      if (!advanceEach(st, scopeStack)) {
        eachStates.pop();
        ip = endAddr;
      } else {
        scope = scopeStack[scopeStack.length - 1];
      }
    } else if (op === 6) {
      const st = eachStates[eachStates.length - 1];
      if (advanceEach(st, scopeStack)) {
        scope = scopeStack[scopeStack.length - 1];
        ip = st.bodyAddr;
      } else {
        eachStates.pop();
        scopeStack.pop();
        scope = scopeStack[scopeStack.length - 1];
        ip = st.endAddr;
      }
    } else if (op === 7) {
      // 正常不会顺序到达（LOOP 已跳转），防御性回退
      const st = eachStates.pop();
      scopeStack.pop();
      scope = scopeStack[scopeStack.length - 1];
      ip = st.endAddr;
    }
  }
  return out.join("");
}

// 推进 each 到下一项并刷新子作用域；返回 false 表示遍历结束
function advanceEach(st, scopeStack) {
  const { arr } = st;
  if (st.idx >= arr.length) return false;
  const item = arr[st.idx++];
  const childScope = st.childScope;
  if (item !== null && typeof item === "object") {
    if (st.cachedKeys === null) st.cachedKeys = Object.keys(item); // 首项记录键结构
    const keys = st.cachedKeys;
    let same = true;
    for (let ki = 0; ki < keys.length; ki++) {
      if (!Object.prototype.hasOwnProperty.call(item, keys[ki])) { same = false; break; }
    }
    if (same) {
      // 快路径：键集合未变，直接覆盖
      for (let ki = 0; ki < keys.length; ki++) childScope[keys[ki]] = item[keys[ki]];
    } else {
      const nk = Object.keys(item);
      for (const k in childScope) if (!(k in item)) delete childScope[k];
      for (let ki = 0; ki < nk.length; ki++) childScope[nk[ki]] = item[nk[ki]];
      st.cachedKeys = nk;
    }
  } else {
    if (st.cachedKeys !== null) { for (const k in childScope) delete childScope[k]; st.cachedKeys = null; }
  }
  childScope.item = item;
  if (scopeStack[scopeStack.length - 1] !== childScope) scopeStack.push(childScope);
  return true;
}

/* =========================================================================
 * 5. HTML 上下文感知净化器
 *    - 危险元素整块移除；注释（含 --!>）移除
 *    - on* 事件 / srcdoc / style / 重复属性清除
 *    - href/src 全量 URL 校验：实体解码 + 控制字符剥离 + 协议白名单
 * ========================================================================= */

const DANGEROUS_RAW = new Set(["script", "style", "iframe", "object", "embed"]);
const DANGEROUS_NESTED = new Set(["svg", "math"]);
const BLOCKED_ATTRS = new Set(["srcdoc", "style"]);

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", sol: "/", tab: "\t", newline: "\n", backslash: "\\",
  semi: ";", equals: "=", num: "#", plus: "+", comma: ",", dollar: "$",
  excl: "!", lpar: "(", rpar: ")", lbrack: "[", rbrack: "]",
  percent: "%", query: "?", at: "@", underscore: "_", hash: "#",
};

const ENTITY_SOURCE = "&#(x?[0-9a-fA-F]+);?|&([a-zA-Z][a-zA-Z0-9]{1,24});?";

function decodeEntitiesOnce(s) {
  return s.replace(new RegExp(ENTITY_SOURCE, "g"), (full, dec, name) => {    if (dec !== undefined) {
      const cp = (dec[0] === "x" || dec[0] === "X") ? parseInt(dec.slice(1), 16) : parseInt(dec, 10);
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return full;
      try { return String.fromCodePoint(cp); } catch { return full; }
    }
    const key = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key) ? NAMED_ENTITIES[key] : full;
  });
}

// 迭代解码至收敛，处理 &amp;colon; -> &colon; -> : 的多重编码
function decodeEntities(s) {
  let prev = s;
  for (let pass = 0; pass < 6; pass++) {
    const next = decodeEntitiesOnce(prev);
    if (next === prev) return next;
    prev = next;
  }
  return prev;
}

function stripControl(s) {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    // C0 控制字符（含 tab/换行）、DEL、C1 一律剥离
    if (c <= 0x1f || c === 0x7f || (c >= 0x80 && c <= 0x9f)) continue;
    out += s[i];
  }
  return out;
}

function hasControl(s) {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f || (c >= 0x80 && c <= 0x9f)) return true;
  }
  return false;
}

// 字符扫描判断 URL 协议是否安全（无正则、无字符串分配）
// 返回：1 安全（含无协议相对路径），0 危险协议，-1 协议相对 URL
function checkUrlScheme(s) {
  const n = s.length;
  if (n === 0) return 1;
  if (s.charCodeAt(0) === 47 && s.charCodeAt(1) === 47) return -1; // 前导 //
  const c0 = s.charCodeAt(0);
  if (!((c0 >= 97 && c0 <= 122) || (c0 >= 65 && c0 <= 90))) return 1;
  let i = 1;
  for (; i < n; i++) {
    const c = s.charCodeAt(i);
    if (c === 58) { // 找到协议结束冒号
      const len = i;
      if (len === 4 && lowerEq(s, 0, "http")) return 1;
      if (len === 5 && lowerEq(s, 0, "https")) return 1;
      if (len === 6 && lowerEq(s, 0, "mailto")) return 1;
      return 0;
    }
    if (!((c >= 97 && c <= 122) || (c >= 65 && c <= 90) || (c >= 48 && c <= 57) ||
      c === 43 || c === 45 || c === 46)) return 1; // 非协议字符，按相对路径处理
  }
  return 1; // 无冒号 -> 相对路径
}

function lowerEq(s, off, target) {
  for (let i = 0; i < target.length; i++) {
    let c = s.charCodeAt(off + i);
    if (c >= 65 && c <= 90) c += 32;
    if (c !== target.charCodeAt(i)) return false;
  }
  return true;
}

function isSafeUrl(raw) {
  const s = String(raw);
  // 极快路径：规范 http:// / https:// 前缀（含大小写变体），无任何特殊字符时直接放行
  if (s.length > 8 && s.indexOf("&") === -1 && s.indexOf("\\") === -1) {
    const c0 = s.charCodeAt(0);
    if ((c0 === 104 || c0 === 72)) { // h/H
      if (startsWithCi(s, "http://") || startsWithCi(s, "https://")) {
        if (!hasControl(s)) return true;
      }
    }
  }
  const n = s.length;
  // 单遍扫描：记录首个非空白位置，检测控制字符/反斜杠/实体标记，并在首段定位协议冒号
  let start = 0;
  while (start < n && isWs(s.charCodeAt(start))) start++;
  let hasSpecial = false;   // 控制字符 / 反斜杠 / & 实体
  let colon = -1;
  let prefixOk = true;      // 冒号前字符是否符合协议文法
  for (let i = start; i < n; i++) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f || (c >= 0x80 && c <= 0x9f) || c === 92 || c === 38) {
      hasSpecial = true; // 92=\ 38=&
    }
    if (colon === -1 && c === 58 && prefixOk) colon = i - start;
    if (colon === -1 && i > start) {
      if (!((c >= 97 && c <= 122) || (c >= 65 && c <= 90) || (c >= 48 && c <= 57) ||
        c === 43 || c === 45 || c === 46)) prefixOk = false;
    }
  }
  let e = n;
  while (e > start && isWs(s.charCodeAt(e - 1))) e--;
  if (e - start === 0) return true;

  if (!hasSpecial) {
    // 快速路径：协议相对 URL 或协议白名单
    if (e - start >= 2 && s.charCodeAt(start) === 47 && s.charCodeAt(start + 1) === 47) return false;
    if (colon < 0 || !prefixOk) return true; // 无协议相对路径
    if (colon === 4) return lowerEq(s, start, "http");
    if (colon === 5) return lowerEq(s, start, "https");
    if (colon === 6) return lowerEq(s, start, "mailto");
    return false;
  }

  // 慢路径：实体解码（迭代至收敛，抵御 &amp;#58; 多重编码）+ 控制字符剥离
  const decoded = stripControl(decodeEntities(s)).trim();
  if (decoded === "") return true;
  const norm = decoded.replace(/\\/g, "/"); // 反斜杠归一化
  return checkUrlScheme(norm) === 1;
}

function startsWithCi(s, prefix) {
  if (s.length < prefix.length) return false;
  for (let i = 0; i < prefix.length; i++) {
    let c = s.charCodeAt(i);
    if (c >= 65 && c <= 90) c += 32;
    if (c !== prefix.charCodeAt(i)) return false;
  }
  return true;
}

function isWs(c) {
  return c === 32 || c === 9 || c === 10 || c === 13 || c === 12 || c === 11;
}

function parseAttrs(text) {
  const attrs = [];
  let i = 0;
  const n = text.length;
  while (i < n) {
    while (i < n && isWs(text.charCodeAt(i))) i++;
    if (i >= n || text[i] === "/" || text[i] === ">") break;
    let j = i;
    while (j < n) {
      const c = text.charCodeAt(j);
      if (isWs(c) || c === 61 || c === 47 || c === 62) break;
      j++;
    }
    const name = text.slice(i, j);
    i = j;
    while (i < n && isWs(text.charCodeAt(i))) i++;
    let value = "";
    if (text[i] === "=") {
      i++;
      while (i < n && isWs(text.charCodeAt(i))) i++;
      if (text[i] === '"' || text[i] === "'") {
        const q = text[i++];
        const start = i;
        while (i < n && text[i] !== q) i++;
        value = text.slice(start, i);
        if (i < n) i++;
      } else {
        const start = i;
        while (i < n) {
          const c = text.charCodeAt(i);
          if (isWs(c) || c === 62) break;
          i++;
        }
        value = text.slice(start, i);
      }
    }
    if (name) attrs.push({ name, value, lower: name.toLowerCase() });
  }
  return attrs;
}

const TAG_NAME_RE = /^[a-zA-Z][a-zA-Z0-9\-:]*/;
const CLOSE_TAG_RES = new Map();
function closeTagRe(name) {
  let re = CLOSE_TAG_RES.get(name);
  if (!re) { re = new RegExp("</" + name + "\\s*>", "ig"); CLOSE_TAG_RES.set(name, re); }
  return re;
}

/* =========================================================================
 * 6. 对外渲染入口
 * ========================================================================= */

export function renderTemplate(tpl, ctx) {
  const counters = { blockedExprs: 0, blockedContexts: 0 };
  const safeCtx = (ctx !== null && typeof ctx === "object") ? ctx : {};
  const nodes = parseTemplate(String(tpl));
  counters.blockedContexts = nodes.ctxBlocks || 0; // 静态结构拦截在解析期一次性计入
  const html = runCode(nodes.code, safeCtx, counters);
  return {
    ok: true,
    html,
    blocked_exprs: counters.blockedExprs,
    blocked_contexts: counters.blockedContexts,
  };
}

/* =========================================================================
 * 7. Metafile 审计：禁用模块最短引用链 + 首屏同步体积预算
 * ========================================================================= */

function isForbiddenModule(mod) {
  if (typeof mod !== "string") return false;
  if (mod.startsWith("node:")) return true;
  return mod.includes("/server/") || mod.includes("/mock/") ||
    mod.includes("/__tests__/") || mod.includes("/.env");
}

function buildInputGraph(meta) {
  const graph = new Map();
  for (const [inputPath, info] of Object.entries(meta.inputs || {})) {
    const deps = [];
    for (const imp of info.imports || []) {
      if (imp && typeof imp.path === "string") deps.push(imp.path);
    }
    graph.set(inputPath, deps);
  }
  return graph;
}

// BFS 求 entry -> target 的最短引用链
function shortestChain(graph, entry, target) {
  if (entry === target) return [entry];
  const queue = [entry];
  const prev = new Map([[entry, null]]);
  let head = 0;
  while (head < queue.length) {
    const cur = queue[head++];
    const deps = graph.get(cur);
    if (!deps) continue;
    for (const dep of deps) {
      if (prev.has(dep)) continue;
      prev.set(dep, cur);
      if (dep === target) {
        const chain = [dep];
        let p = cur;
        while (p !== null) { chain.push(p); p = prev.get(p); }
        return chain.reverse();
      }
      queue.push(dep);
    }
  }
  return null;
}

function auditMetaObject(meta) {
  const forbiddenLeaks = [];
  const budgetViolations = [];
  const graph = buildInputGraph(meta);
  const outputs = meta.outputs || {};
  const maxInitial = typeof meta.maxInitialBytes === "number" ? meta.maxInitialBytes : Infinity;
  const seenLeak = new Set();

  // ---- 禁用模块溯源 ----
  for (const [chunkName, outInfo] of Object.entries(outputs)) {
    const entry = outInfo.entryPoint;
    if (!entry) continue;
    for (const mod of Object.keys(outInfo.inputs || {})) {
      if (!isForbiddenModule(mod)) continue;
      const key = chunkName + "|" + mod;
      if (seenLeak.has(key)) continue;
      seenLeak.add(key);
      const chain = shortestChain(graph, entry, mod) || [entry, mod];
      forbiddenLeaks.push({ chunk: chunkName, module: mod, import_chain: chain });
    }
  }

  // ---- 首屏预算：仅同步 import-statement 依赖，dynamic-import 排除 ----
  const chunkDeps = new Map();
  for (const [name, info] of Object.entries(outputs)) {
    const sync = [];
    for (const imp of info.imports || []) {
      if (imp && imp.kind === "import-statement" && typeof imp.path === "string") sync.push(imp.path);
    }
    chunkDeps.set(name, sync);
  }
  for (const [name, info] of Object.entries(outputs)) {
    if (!info.entryPoint) continue;
    const visited = new Set();
    const stack = [name];
    let total = 0;
    while (stack.length) {
      const cur = stack.pop();
      if (visited.has(cur)) continue;
      visited.add(cur);
      const curInfo = outputs[cur];
      if (curInfo && typeof curInfo.bytes === "number") total += curInfo.bytes;
      const deps = chunkDeps.get(cur);
      if (deps) for (const d of deps) if (!visited.has(d)) stack.push(d);
    }
    if (total > maxInitial) {
      budgetViolations.push({ entry_chunk: name, initial_bytes: total, limit_bytes: maxInitial });
    }
  }

  return { forbiddenLeaks, budgetViolations };
}

/* =========================================================================
 * 8. SourceMap v3 逆向：Base64-VLQ 解码 + 凭据精确定位
 * ========================================================================= */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_IDX = (() => {
  const m = new Int8Array(128).fill(-1);
  for (let i = 0; i < B64.length; i++) m[B64.charCodeAt(i)] = i;
  return m;
})();

function decodeBase64(s) {
  return Buffer.from(s.replace(/\s/g, ""), "base64").toString("utf8");
}

// 解码全部 mappings，返回 source 索引 -> 段数组（段含生成/源行列，跨行自动重置）
function decodeMappings(mappings) {
  const bySource = new Map();
  let genLine = 0;
  let genCol = 0, srcIdx = 0, srcLine = 0, srcCol = 0;
  let i = 0;
  const n = mappings.length;

  function readVLQ() {
    let result = 0;
    let shift = 0;
    let cont;
    do {
      if (i >= n) return null;
      const digit = B64_IDX[mappings.charCodeAt(i++)];
      if (digit < 0) return null;
      cont = digit & 32;
      result += (digit & 31) << shift;
      shift += 5;
    } while (cont);
    const neg = result & 1;
    result >>= 1;
    return neg ? -result : result;
  }

  while (i < n) {
    const c = mappings[i];
    if (c === ";") { genLine++; genCol = 0; i++; continue; }
    if (c === ",") { i++; continue; }
    const dGen = readVLQ();
    if (dGen === null) { i++; continue; }
    genCol += dGen;
    const dSrc = readVLQ();
    if (dSrc !== null) {
      srcIdx += dSrc;
      const dLine = readVLQ();
      const dCol = readVLQ();
      if (dLine !== null && dCol !== null) {
        srcLine += dLine;
        srcCol += dCol;
        let list = bySource.get(srcIdx);
        if (!list) { list = []; bySource.set(srcIdx, list); }
        list.push({ genLine, genCol, srcLine, srcCol });
      }
      if (i < n && mappings[i] !== ";" && mappings[i] !== ",") readVLQ(); // name 段消费
    }
  }
  return bySource;
}

const SECRET_PATTERN_SOURCES = [
  { name: "aws_access_key", source: "AKIA[0-9A-Z]{16}" },
  { name: "stripe_live_key", source: "sk_live_[A-Za-z0-9]{12,}" },
  { name: "webhook_secret", source: "WEBHOOK_SECRET\\s*=\\s*[\"'][^\"'\\n]{6,}[\"']" },
];

// 二分查找覆盖源位置 (srcLine, srcCol) 的段，精确生成位置 = 段生成列 + 源内列偏移
function locateGenerated(bySource, srcLine, srcCol) {
  let best = null;
  for (const list of bySource.values()) {
    let lo = 0, hi = list.length - 1, pick = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const s = list[mid];
      if (s.srcLine < srcLine || (s.srcLine === srcLine && s.srcCol <= srcCol)) {
        pick = mid; lo = mid + 1;
      } else hi = mid - 1;
    }
    if (pick >= 0 && list[pick].srcLine === srcLine) {
      const s = list[pick];
      const cand = { genLine: s.genLine, genCol: s.genCol + (srcCol - s.srcCol) };
      if (!best || cand.genLine > best.genLine ||
        (cand.genLine === best.genLine && cand.genCol >= best.genCol)) best = cand;
    }
  }
  return best;
}

function scanSourceContent(content, sourceLabel, bySource, secretFindings, mapLabel) {
  const lineStart = [0];
  for (let i = 0; i < content.length; i++) if (content[i] === "\n") lineStart.push(i + 1);

  for (const pat of SECRET_PATTERN_SOURCES) {
    const re = new RegExp(pat.source, "g"); // 全新实例，杜绝全局正则 lastIndex 跨源残留
    let m;
    while ((m = re.exec(content)) !== null) {
      const pos = m.index;
      let line = 0;
      while (line < lineStart.length - 1 && lineStart[line + 1] <= pos) line++;
      const column = pos - lineStart[line];
      const finding = {
        type: pat.name,
        map: mapLabel,
        source: sourceLabel,
        line: line + 1,
        column,
        match: m[0],
      };
      if (bySource) {
        const located = locateGenerated(bySource, line, column);
        if (located) {
          finding.generated_line = located.genLine + 1;
          finding.generated_column = located.genCol;
        }
      }
      secretFindings.push(finding);
      if (m.index === re.lastIndex) re.lastIndex++;
    }
  }
}

function auditSourceMap(mapObj, mapLabel, secretFindings) {
  if (!mapObj || mapObj.version !== 3 || !Array.isArray(mapObj.sources) || !Array.isArray(mapObj.sourcesContent)) return;
  let bySource = null;
  if (typeof mapObj.mappings === "string") {
    try { bySource = decodeMappings(mapObj.mappings); } catch { bySource = null; }
  }
  for (let s = 0; s < mapObj.sourcesContent.length; s++) {
    const content = mapObj.sourcesContent[s];
    if (typeof content !== "string") continue;
    const label = mapObj.sources[s] || ("source#" + s);
    scanSourceContent(content, label, bySource, secretFindings, mapLabel);
  }
}

/* =========================================================================
 * 9. 目录扫描与 metaaudit 入口
 * ========================================================================= */

function walkJsFiles(root) {
  const results = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const ent of entries) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else if (ent.isFile() && (ent.name.endsWith(".js") || ent.name.endsWith(".mjs"))) results.push(full);
    }
  }
  return results.sort();
}

const INLINE_MAP_SOURCE = "//[#@]\\s*sourceMappingURL=data:application/json(?:;charset=[^;,]*)?(?:;base64)?,([A-Za-z0-9+/=]+)";
const FILE_MAP_SOURCE = "//[#@]\\s*sourceMappingURL=(\\S+)";

function inlineMapsOf(code) {
  const re = new RegExp(INLINE_MAP_SOURCE, "g");
  const out = [];
  let m;
  while ((m = re.exec(code)) !== null) out.push(m[1]);
  return out;
}

function fileMapsOf(code) {
  const re = new RegExp(FILE_MAP_SOURCE, "g");
  const out = [];
  let m;
  while ((m = re.exec(code)) !== null) out.push(m[1]);
  return out;
}

function auditMapsInDir(root, secretFindings) {
  const seenMaps = new Set();

  for (const file of walkJsFiles(root)) {
    const code = fs.readFileSync(file, "utf8");
    const rel = path.relative(root, file);

    // 内联 SourceMap
    for (const b64 of inlineMapsOf(code)) {
      try {
        auditSourceMap(JSON.parse(decodeBase64(b64)), rel + " (inline)", secretFindings);
      } catch { /* 损坏 map 忽略 */ }
    }

    // 外链 SourceMap（支持 query 与相对路径）
    for (const ref of fileMapsOf(code)) {
      if (ref.startsWith("data:")) continue;
      const mapPath = path.resolve(path.dirname(file), ref.split("?")[0]);
      if (seenMaps.has(mapPath)) continue;
      seenMaps.add(mapPath);
      try {
        auditSourceMap(JSON.parse(fs.readFileSync(mapPath, "utf8")), path.relative(root, mapPath), secretFindings);
      } catch { /* 缺失或损坏 */ }
    }
  }

  // 独立 .map 文件（未被引用时同样扫描）
  const walkAll = (d) => {
    let entries;
    try { entries = fs.readdirSync(d, { withFileTypes: true }); } catch { return; }
    for (const ent of entries) {
      const full = path.join(d, ent.name);
      if (ent.isDirectory()) { walkAll(full); continue; }
      if (!ent.name.endsWith(".map") || seenMaps.has(full)) continue;
      seenMaps.add(full);
      try {
        auditSourceMap(JSON.parse(fs.readFileSync(full, "utf8")), path.relative(root, full), secretFindings);
      } catch { /* ignore */ }
    }
  };
  walkAll(root);
}

export function auditMetafile(distDir) {
  const root = path.resolve(distDir);
  const metaPath = path.join(root, "metafile.json");
  let forbiddenLeaks = [];
  let budgetViolations = [];
  if (fs.existsSync(metaPath)) {
    const meta = JSON.parse(fs.readFileSync(metaPath, "utf8"));
    const r = auditMetaObject(meta);
    forbiddenLeaks = r.forbiddenLeaks;
    budgetViolations = r.budgetViolations;
  }
  const secretFindings = [];
  auditMapsInDir(root, secretFindings);
  return {
    ok: true,
    forbidden_leaks: forbiddenLeaks,
    budget_violations: budgetViolations,
    secret_findings: secretFindings,
  };
}

// 供基准/程序化调用的纯内存审计（无磁盘 IO）
export function auditInMemory(meta, files) {
  const r = auditMetaObject(meta);
  const secretFindings = [];
  for (const [name, code] of Object.entries(files || {})) {
    if (!(name.endsWith(".js") || name.endsWith(".mjs"))) continue;
    for (const b64 of inlineMapsOf(code)) {
      try { auditSourceMap(JSON.parse(decodeBase64(b64)), name + " (inline)", secretFindings); } catch { /* 损坏 map */ }
    }
  }
  for (const [name, content] of Object.entries(files || {})) {
    if (!name.endsWith(".map")) continue;
    try { auditSourceMap(JSON.parse(content), name, secretFindings); } catch { /* ignore */ }
  }
  return {
    ok: true,
    forbidden_leaks: r.forbiddenLeaks,
    budget_violations: r.budgetViolations,
    secret_findings: secretFindings,
  };
}

/* =========================================================================
 * 10. 基准：大规模嵌套渲染 + 元数据/SourceMap 审计
 * ========================================================================= */

function buildBenchMeta() {
  const inputs = {
    "src/main.tsx": { imports: [{ path: "src/a.ts" }, { path: "src/lazy.ts" }] },
    "src/a.ts": { imports: [{ path: "src/b.ts" }] },
    "src/b.ts": { imports: [{ path: "src/server/secret.ts" }, { path: "node:fs" }] },
    "src/server/secret.ts": { imports: [] },
    "src/lazy.ts": { imports: [] },
  };
  const outputs = {
    "main.js": {
      bytes: 900000,
      entryPoint: "src/main.tsx",
      imports: [{ path: "vendor.js", kind: "import-statement" }],
      inputs: {
        "src/main.tsx": {}, "src/a.ts": {}, "src/b.ts": {},
        "src/server/secret.ts": {}, "node:fs": {},
      },
    },
    "vendor.js": { bytes: 200000, imports: [], inputs: {} },
    "lazy.js": {
      bytes: 5000000, // 动态懒加载块，必须排除在首屏预算外
      imports: [],
      inputs: {
        "src/lazy.ts": {}, "src/mock/data.ts": {},
        "src/__tests__/x.ts": {}, ".env.prod": {},
      },
    },
  };
  return { maxInitialBytes: 1000000, inputs, outputs };
}

function buildBenchMap() {
  const sourceContent = [
    "const key = 'AKIAIOSFODNN7EXAMPLE';\n",
    "const stripe = 'sk_live_abcdefghijklmnop1234';\n",
    "process.env.WEBHOOK_SECRET = \"whsec_abcdef123456\";\n",
  ].join("");
  return JSON.stringify({
    version: 3,
    file: "bundle.js",
    sources: ["src/config.ts"],
    sourcesContent: [sourceContent],
    names: [],
    mappings: "AAAA;AACA;AACA",
  });
}

function runBench() {
  const t0 = performance.now();
  const tpl = "<div>{{#each items}}<a href=\"{{url}}\">{{name}}</a>{{#if active}}<b>on</b>{{/if}}{{/each}}</div>";
  const items = [];
  for (let i = 0; i < 4000; i++) {
    items.push({ name: "item_" + i, url: "https://ok.test/" + i, active: i % 2 === 0 });
  }
  const ctx = { items };
  let r = renderTemplate(tpl, ctx);
  for (let k = 0; k < 199; k++) r = renderTemplate(tpl, ctx);

  const meta = buildBenchMeta();
  const files = { "bundle.js.map": buildBenchMap(), "bundle.js": "//# sourceMappingURL=bundle.js.map\n" };
  let audit = null;
  for (let k = 0; k < 50; k++) audit = auditInMemory(meta, files);

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
    html_len: r.html.length,
    leaks: audit.forbidden_leaks.length,
    violations: audit.budget_violations.length,
    secrets: audit.secret_findings.length,
  };
}

/* =========================================================================
 * 11. CLI
 * ========================================================================= */

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg1, arg2] = process.argv.slice(2);
  if (cmd === "render") {
    console.log(JSON.stringify(renderTemplate(fs.readFileSync(arg1, "utf8"), JSON.parse(fs.readFileSync(arg2, "utf8")))));
  } else if (cmd === "metaaudit") {
    console.log(JSON.stringify(auditMetafile(arg1)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    process.exit(2);
  }
}
