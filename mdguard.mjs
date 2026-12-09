import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

/* =========================================================================
 *  Shared primitives
 * ========================================================================= */

const isIdStart = (c) =>
  (c >= "a" && c <= "z") || (c >= "A" && c <= "Z") || c === "_" || c === "$";
const isIdPart = (c) => isIdStart(c) || (c >= "0" && c <= "9");
const isSpace = (c) =>
  c === " " || c === "\t" || c === "\n" || c === "\r" || c === "\f" || c === "\v";
const isNameChar = (c) =>
  (c >= "a" && c <= "z") || (c >= "A" && c <= "Z") ||
  (c >= "0" && c <= "9") || c === "-" || c === ":" || c === "_" || c === ".";
function isDoctype(s, i) {
  // s[i] === "<", s[i+1] === "!"
  return s[i + 2] === "d" || s[i + 2] === "D";
}

const ESC_LOOKUP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};
const ESC_RE = /[&<>"']/g;

function escapeHtml(s) {
  if (s.length < 24) {
    let out = "";
    for (let i = 0; i < s.length; i++) {
      const c = s[i];
      const r = ESC_LOOKUP[c];
      out += r ? r : c;
    }
    return out;
  }
  return s.replace(ESC_RE, (c) => ESC_LOOKUP[c]);
}

// Strip non-newline ASCII control chars then HTML-escape.
function safeText(s) {
  let v = s;
  for (let k = 0; k < v.length; k++) {
    const code = v.charCodeAt(k);
    if ((code <= 0x1f && code !== 0x09 && code !== 0x0a && code !== 0x0d) ||
      code === 0x7f) {
      v = v.replace(TEXT_CTRL_RE, "");
      break;
    }
  }
  return escapeHtml(v);
}

/* ----------------------------- HTML entities ---------------------------- */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'",
  colon: ":", semi: ";", comma: ",", period: ".", excl: "!", quest: "?",
  num: "#", ast: "*", sol: "/", bsol: "\\", equals: "=", plus: "+",
  minus: "−", hyphen: "‐", lowbar: "_", tilde: "˜",
  hat: "^", dollar: "$", percent: "%", percnt: "%", lpar: "(", rpar: ")",
  lbrack: "[", rbrack: "]", lbrace: "{", rbrace: "}", verbar: "|", vert: "|",
  brvbar: "¦", frasl: "⁄",
  nbsp: " ", space: " ", Tab: "\t", tab: "\t", NewLine: "\n", newline: "\n",
  ensp: " ", emsp: " ", thinsp: " ",
  cent: "¢", pound: "£", yen: "¥", euro: "€",
  curren: "¤", fnof: "ƒ",
  copy: "©", reg: "®", trade: "™", ordf: "ª", ordm: "º",
  deg: "°", micro: "µ", para: "¶", sect: "§",
  middot: "·", bull: "•", hellip: "…", prime: "′",
  Prime: "″", ndash: "–", mdash: "—",
  lsquo: "‘", rsquo: "’", sbquo: "‚",
  ldquo: "“", rdquo: "”", bdquo: "„",
  laquo: "«", raquo: "»", shy: "­", not: "¬",
  macr: "¯", acute: "´", cedil: "¸", uml: "¨",
  circ: "ˆ", ring: "˚", times: "×", divide: "÷",
  frac12: "½", frac14: "¼", frac34: "¾",
  sup1: "¹", sup2: "²", sup3: "³", plusmn: "±",
  part: "∂", forall: "∀", exist: "∃", empty: "∅",
  nabla: "∇", prod: "∏", sum: "∑", radic: "√",
  prop: "∝", infin: "∞", ang: "∠", and: "∧", or: "∨",
  cap: "∩", cup: "∪", int: "∫", there4: "∴", sim: "∼",
  cong: "≅", asymp: "≈", ne: "≠", equiv: "≡", le: "≤",
  ge: "≥", sub: "⊂", sup: "⊃", sube: "⊆", supe: "⊇",
  oplus: "⊕", otimes: "⊗", perp: "⊥", sdot: "⋅",
  lceil: "⌈", rceil: "⌉", lfloor: "⌊", rfloor: "⌋",
  lang: "⟨", rang: "⟩", loz: "◊",
  spades: "♠", clubs: "♣", hearts: "♥", diams: "♦",
  dagger: "†", Dagger: "‡",
  larr: "←", uarr: "↑", rarr: "→", darr: "↓", harr: "↔",
  crarr: "↵", lArr: "⇐", uArr: "⇑", rArr: "⇒",
  dArr: "⇓", hArr: "⇔",
  Agrave: "À", Aacute: "Á", Acirc: "Â", Atilde: "Ã",
  Auml: "Ä", Aring: "Å", AElig: "Æ", Ccedil: "Ç",
  Egrave: "È", Eacute: "É", Ecirc: "Ê", Euml: "Ë",
  Igrave: "Ì", Iacute: "Í", Icirc: "Î", Iuml: "Ï",
  ETH: "Ð", Ntilde: "Ñ", Ograve: "Ò", Oacute: "Ó",
  Ocirc: "Ô", Otilde: "Õ", Ouml: "Ö", Oslash: "Ø",
  Ugrave: "Ù", Uacute: "Ú", Ucirc: "Û", Uuml: "Ü",
  Yacute: "Ý", THORN: "Þ", szlig: "ß",
  agrave: "à", aacute: "á", acirc: "â", atilde: "ã",
  auml: "ä", aring: "å", aelig: "æ", ccedil: "ç",
  egrave: "è", eacute: "é", ecirc: "ê", euml: "ë",
  igrave: "ì", iacute: "í", icirc: "î", iuml: "ï",
  eth: "ð", ntilde: "ñ", ograve: "ò", oacute: "ó",
  ocirc: "ô", otilde: "õ", ouml: "ö", oslash: "ø",
  ugrave: "ù", uacute: "ú", ucirc: "û", uuml: "ü",
  yacute: "ý", thorn: "þ", yuml: "ÿ", OElig: "Œ",
  oelig: "œ", Scaron: "Š", scaron: "š", Yuml: "Ÿ",
};

function codePointToUtf(cp) {
  if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff) || cp < 0) {
    return "�";
  }
  try {
    return String.fromCodePoint(cp);
  } catch {
    return "�";
  }
}

// Returns { value, next } when an entity starts at s[i] === "&", else null.
function matchEntity(s, i) {
  const n = s.length;
  if (s[i + 1] === "#") {
    let j = i + 2;
    let hex = false;
    if (s[j] === "x" || s[j] === "X") {
      hex = true;
      j++;
    }
    const start = j;
    if (hex) {
      while (j < n && ((s[j] >= "0" && s[j] <= "9") ||
        (s[j] >= "a" && s[j] <= "f") || (s[j] >= "A" && s[j] <= "F"))) j++;
    } else {
      while (j < n && s[j] >= "0" && s[j] <= "9") j++;
    }
    if (j === start) return null;
    if (s[j] === ";") j++;
    const cp = parseInt(s.slice(start, j - (s[j - 1] === ";" ? 1 : 0)), hex ? 16 : 10);
    return { value: codePointToUtf(cp), next: j };
  }
  let j = i + 1;
  const start = j;
  while (j < n && ((s[j] >= "a" && s[j] <= "z") || (s[j] >= "A" && s[j] <= "Z") ||
    (s[j] >= "0" && s[j] <= "9"))) j++;
  if (j === start) return null;
  const name = s.slice(start, j);
  if (s[j] === ";") {
    const named = NAMED_ENTITIES[name];
    if (named !== undefined) {
      return { value: named, next: j + 1 };
    }
    return null;
  }
  // Legacy named entity without semicolon, only when not followed by alnum.
  if (j < n && isIdPart(s[j])) return null;
  const named = NAMED_ENTITIES[name];
  if (named !== undefined) {
    return { value: named, next: j };
  }
  return null;
}

function decodeEntities(s) {
  const out = [];
  let i = 0;
  const n = s.length;
  let runStart = 0;
  while (i < n) {
    if (s[i] === "&") {
      const m = matchEntity(s, i);
      if (m) {
        if (runStart < i) out.push(s.slice(runStart, i));
        out.push(m.value);
        i = m.next;
        runStart = i;
        continue;
      }
    }
    i++;
  }
  if (runStart < n) out.push(s.slice(runStart, n));
  return out.join("");
}

/* --------------------------- URL policy engine --------------------------- */

const SENSITIVE_NAMES = new Set([
  "window", "document", "location", "body", "forms", "scripts", "cookie",
  "domain", "parent", "top", "self", "defaultview", "createelement",
  "getelementbyid", "__proto__", "prototype", "constructor",
]);

const DATA_IMG_RE = /^data:image\/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}$/;
const SCHEME_RE = /^([a-zA-Z][a-zA-Z0-9+.-]*):/;
const HTTP_RE = /^https?:\/\/[^/\s"'<>\\`][^"'<>\\`]*$/i;
const MAILTO_RE = /^mailto:[^\s"'<>\\`?][^\s"'<>\\`]*(?:\?[^\s"'<>\\`]*)?$/i;

// Returns the sanitized URL string, or null when the destination is rejected.
function sanitizeUrl(raw, isImage) {
  if (raw == null) return null;
  let s = String(raw);
  // 1. strip outer angle brackets
  if (s.length >= 2 && s.charCodeAt(0) === 60 /* < */ && s.charCodeAt(s.length - 1) === 62 /* > */) {
    s = s.slice(1, -1);
  }
  // Fast path: clean URL with no backslashes, entities, controls or quotes.
  if (s.indexOf("\\") === -1 && s.indexOf("&") === -1) {
    let hasCtrl = false;
    let hasDanger = false;
    for (let i = 0; i < s.length; i++) {
      const code = s.charCodeAt(i);
      if (code <= 0x20 || code === 0x7f) { hasCtrl = true; break; }
      const c = s[i];
      if (c === '"' || c === "'" || c === "<" || c === ">" || c === "`") {
        hasDanger = true;
        break;
      }
    }
    if (hasDanger) return null;
    if (!hasCtrl) return validateCleanUrl(s, isImage);
    // control chars present: fall through to the full stripping pipeline
  }
  // 2. markdown backslash unescaping
  if (s.indexOf("\\") !== -1) {
    let t = "";
    for (let i = 0; i < s.length; i++) {
      if (s[i] === "\\" && i + 1 < s.length) { i++; t += s[i]; }
      else t += s[i];
    }
    s = t;
  }
  // 3. full HTML entity decode (named / decimal / hex, semicolon optional)
  if (s.indexOf("&") !== -1) s = decodeEntities(s);
  // 4. strip ASCII control chars (<= 0x20 incl. space, and 0x7F)
  s = s.replace(CTRL_RE, "");
  if (!s) return null;
  // hard reject characters that could break out of a quoted attribute
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === '"' || c === "'" || c === "<" || c === ">" || c === "\\" ||
      c === "`") {
      return null;
    }
  }
  return validateCleanUrl(s, isImage);
}

function validateCleanUrl(s, isImage) {
  const m = SCHEME_RE.exec(s);
  if (m) {
    const scheme = m[1].toLowerCase();
    if (scheme === "http" || scheme === "https") {
      return HTTP_RE.test(s) ? s : null;
    }
    if (scheme === "mailto") {
      return MAILTO_RE.test(s) ? s : null;
    }
    if (isImage && scheme === "data") {
      return DATA_IMG_RE.test(s) ? s : null;
    }
    return null; // javascript:, vbscript:, file:, ... all blocked
  }
  // protocol-relative URLs are forbidden
  if (s.charCodeAt(0) === 47 /* / */ && s.charCodeAt(1) === 47) return null;
  // fragment references must not clobber sensitive globals
  if (s.charCodeAt(0) === 35 /* # */) {
    const frag = s.slice(1);
    if (SENSITIVE_NAMES.has(frag.toLowerCase())) return null;
    return s;
  }
  // safe relative path
  return s;
}

const CTRL_RE = /[\x00-\x20\x7F]/g;
const TEXT_CTRL_RE = /[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g;

/* ------------------------- Inline HTML sanitizer ------------------------ */

const ALLOWED_TAGS = new Set([
  "b", "strong", "i", "em", "code", "del", "s", "sub", "sup",
  "br", "hr", "span", "a", "img",
]);
const VOID_TAGS = new Set(["br", "hr", "img"]);
const DANGEROUS_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math", "form",
  "input", "button", "select", "textarea", "template", "noscript", "title",
  "xmp", "details", "meta", "link", "base",
]);
const MAX_HTML_DEPTH = 64;

function sanitizeAttrName(raw) {
  let s = "";
  for (const c of raw) {
    if (c === "\0") s += "�";
    else s += c;
  }
  return s.toLowerCase();
}

// Parse the inner text of an opening tag into normalized attribute pairs.
function parseAttributes(text, stats) {
  const attrs = [];
  const seen = new Set();
  let i = 0;
  const n = text.length;
  while (i < n) {
    while (i < n && isSpace(text[i])) i++;
    if (i >= n || text[i] === ">") break;
    if (text[i] === "/") { i++; continue; } // bare slash is a token separator
    const nameStart = i;
    while (i < n && !isSpace(text[i]) && text[i] !== "=" && text[i] !== "/" &&
      text[i] !== ">" && text[i] !== "<") i++;
    let name = text.slice(nameStart, i);
    while (i < n && isSpace(text[i])) i++;
    let value = null;
    let hadValue = false;
    if (text[i] === "=") {
      hadValue = true;
      i++;
      while (i < n && isSpace(text[i])) i++;
      if (text[i] === '"' || text[i] === "'") {
        const q = text[i++];
        const vStart = i;
        while (i < n && text[i] !== q) i++;
        value = text.slice(vStart, i);
        if (i < n) i++; // closing quote
      } else {
        const vStart = i;
        // unquoted: whitespace, > and bare / all terminate the value
        while (i < n && !isSpace(text[i]) && text[i] !== ">" && text[i] !== "/") i++;
        value = text.slice(vStart, i);
      }
    }
    if (!name) break;
    name = sanitizeAttrName(name);
    if (hadValue) value = decodeEntities(value == null ? "" : value);
    if (seen.has(name)) {
      // duplicate attribute: first value wins, later ones are dropped
      stats.droppedAttrs++;
      continue;
    }
    seen.add(name);
    attrs.push([name, hadValue ? value : null]);
  }
  return attrs;
}

class HtmlSanitizer {
  constructor(stats) {
    this.stats = stats;
    this.stack = []; // { tag, policy: "allow" }
    this.out = [];
    this.skip = 0;   // number of nested dangerous open tags being skipped
  }

  get depth() {
    return this.stack.length + this.skip;
  }

  // Inline text node while not inside a dropped subtree: decode then escape.
  text(s) {
    if (this.skip > 0) return;
    let v = s;
    if (v.indexOf("&") !== -1) v = decodeEntities(v);
    // control characters never survive into rendered output
    for (let k = 0; k < v.length; k++) {
      const code = v.charCodeAt(k);
      if ((code <= 0x1f && code !== 0x09 && code !== 0x0a && code !== 0x0d) ||
        code === 0x7f) {
        v = v.replace(TEXT_CTRL_RE, "");
        break;
      }
    }
    this.out.push(escapeHtml(v));
  }

  // Handle raw markup starting at s[i] === "<"; returns new index.
  markup(s, i) {
    const n = s.length;
    // comments, including mutated "<!-- ... --!>" and "<!-- ... --!>"
    if (s.startsWith("<!--", i)) {
      let j = i + 4;
      let end = -1;
      while (j < n) {
        if (s.startsWith("--!>", j)) { end = j + 4; break; }
        if (s.startsWith("-->", j)) { end = j + 3; break; }
        j++;
      }
      if (end === -1) end = n; // unterminated comment swallows the remainder
      return end;
    }
    // CDATA / processing instructions / doctypes are treated as raw junk
    if (s.startsWith("<![", i) || s.startsWith("<?", i) || isDoctype(s, i)) {
      const end = s.indexOf(">", i);
      return end === -1 ? n : end + 1;
    }
    // closing tag
    if (s[i + 1] === "/") {
      let j = i + 2;
      while (j < n && isSpace(s[j])) j++;
      const nameStart = j;
      while (j < n && isNameChar(s[j])) j++;
      if (j === nameStart) {
        // malformed "< / ...": treat the single < as text
        this.text("<");
        return i + 1;
      }
      const tag = s.slice(nameStart, j).toLowerCase();
      let end = s.indexOf(">", j);
      if (end === -1) end = n - 1;
      const consumedTo = end + 1;
      if (this.skip > 0) {
        if (DANGEROUS_TAGS.has(tag)) this.skip--;
        return consumedTo;
      }
      for (let k = this.stack.length - 1; k >= 0; k--) {
        if (this.stack[k].tag === tag) {
          while (this.stack.length > k) {
            const open = this.stack.pop();
            this.out.push(`</${open.tag}>`);
          }
          break;
        }
      }
      return consumedTo;
    }
    // opening tag — manual linear scan to avoid regex backtracking
    let j = i + 1;
    while (j < n && isSpace(s[j])) j++;
    const nameStart = j;
    while (j < n && isNameChar(s[j])) j++;
    if (j === nameStart) {
      this.text("<");
      return i + 1;
    }
    const tag = s.slice(nameStart, j).toLowerCase();
    const attrStart = j;
    let end = -1;
    let trailingSlash = false;
    let inQuote = "";
    while (j < n) {
      const ch = s[j];
      if (inQuote) {
        if (ch === inQuote) inQuote = "";
        j++;
        continue;
      }
      if (ch === '"' || ch === "'") {
        inQuote = ch;
        j++;
        continue;
      }
      if (ch === ">") { end = j; break; }
      j++;
    }
    if (end === -1) end = n; // unterminated tag
    else {
      let k = end - 1;
      while (k >= attrStart && isSpace(s[k])) k--;
      if (s[k] === "/") trailingSlash = true;
    }
    const inner = s.slice(attrStart, end);
    const consumedTo = end + 1;
    const selfClose = trailingSlash || VOID_TAGS.has(tag);

    if (DANGEROUS_TAGS.has(tag)) {
      this.stats.droppedTags++;
      if (!VOID_TAGS.has(tag)) this.skip++;
      return consumedTo;
    }
    if (this.skip > 0) return consumedTo;

    if (!ALLOWED_TAGS.has(tag)) {
      // non-whitelisted, non-dangerous tag: strip the shell, keep children
      return consumedTo;
    }
    if (this.depth >= MAX_HTML_DEPTH) {
      this.stats.droppedTags++;
      this.text(s.slice(i, consumedTo));
      return consumedTo;
    }
    const attrs = parseAttributes(inner, this.stats);
    const kept = [];
    for (const [name, value] of attrs) {
      if (name.charCodeAt(0) === 111 /* o */ && name.charCodeAt(1) === 110 /* n */) {
        this.stats.droppedAttrs++; // all on* event handlers
        continue;
      }
      if (name === "id" && value != null &&
        SENSITIVE_NAMES.has(String(value).toLowerCase())) {
        this.stats.droppedAttrs++; // DOM clobbering guard
        continue;
      }
      if (value != null && (name === "href" || name === "src")) {
        const safe = sanitizeUrl(value, tag === "img" && name === "src");
        if (safe === null) {
          this.stats.droppedAttrs++;
          continue;
        }
        kept.push([name, safe]);
        continue;
      }
      kept.push([name, value]);
    }
    let serialized = `<${tag}`;
    for (const [name, value] of kept) {
      if (value === null) serialized += ` ${name}`;
      else serialized += ` ${name}="${escapeHtml(value)}"`;
    }
    if (VOID_TAGS.has(tag)) {
      serialized += " />";
      this.out.push(serialized);
      return consumedTo;
    }
    if (selfClose) serialized += " /";
    this.out.push(serialized + ">");
    this.stack.push({ tag });
    return consumedTo;
  }

  flush() {
    while (this.stack.length) {
      const open = this.stack.pop();
      this.out.push(`</${open.tag}>`);
    }
    return this.out.join("");
  }
}

/* --------------------------- Markdown renderer -------------------------- */

const REFDEF_RE = /^ {0,3}\[([^\]\n]+)\]:\s*(\S+)(?:\s+["'(][^\n]*["')])?\s*$/;
const HEADING_RE = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/;

// Manual fence opener: up to 3 leading spaces, then 3+ identical ` or ~.
function matchFence(line) {
  let j = 0;
  while (j < 3 && line[j] === " ") j++;
  const ch = line[j];
  if (ch !== "`" && ch !== "~") return null;
  const start = j;
  while (line[j] === ch) j++;
  const len = j - start;
  if (len < 3) return null;
  return { ch, len };
}

function isBlank(line) {
  for (let k = 0; k < line.length; k++) {
    const c = line[k];
    if (c !== " " && c !== "\t" && c !== "\r" && c !== "\f" && c !== "\v") {
      return false;
    }
  }
  return true;
}

function isFenceClose(line, ch, len) {
  const t = line.trim();
  if (!t) return false;
  if (t[0] !== ch) return false;
  let k = 0;
  while (k < t.length && t[k] === ch) k++;
  return k >= len && t.slice(k).trim() === "";
}

function findClosingBracket(s, i) {
  // s[i] === "[" ; returns index of matching "]" or -1
  let depth = 0;
  for (let j = i; j < s.length; j++) {
    if (s[j] === "\\") { j++; continue; }
    if (s[j] === "[") depth++;
    else if (s[j] === "]") {
      depth--;
      if (depth === 0) return j;
    }
  }
  return -1;
}

function parseDest(s, i) {
  // parse a (...) destination starting at s[i] === "("; balanced parens allowed
  let depth = 0;
  let j = i;
  for (; j < s.length; j++) {
    const c = s[j];
    if (c === "\\") { j++; continue; }
    if (c === "(") depth++;
    else if (c === ")") {
      depth--;
      if (depth === 0) return { dest: s.slice(i + 1, j), next: j + 1 };
    }
  }
  return null;
}

const ESCAPABLE = new Set(
  "\\`*_{}[]()#+-.!~<>\"'&|".split(""));
function isEscapable(c) {
  return ESCAPABLE.has(c);
}

// Fenced code: strip controls (newlines/tabs kept) then escape.
function escapeCode(code) {
  return escapeHtml(code.replace(TEXT_CTRL_RE, ""));
}

function labelHasMarkup(text) {
  for (let k = 0; k < text.length; k++) {
    const c = text[k];
    if (c === "`" || c === "[" || c === "<" || c === "&" || c === "!" ||
      c === "\\" || c === "]") {
      return true;
    }
  }
  return false;
}

// Manual autolink scan starting at s[i] === "<".
// Returns { raw, target, len } or null. Handles <scheme:url> and <email@host>.
function scanAutolink(s, i) {
  const n = s.length;
  let j = i + 1;
  const start = j;
  let hasAt = false;
  let hasColon = false;
  while (j < n) {
    const c = s[j];
    if (c === ">") break;
    if (isSpace(c) || c === "<") return null;
    if (c === "@") hasAt = true;
    if (c === ":") hasColon = true;
    j++;
  }
  if (j >= n || j === start) return null;
  const raw = s.slice(start, j);
  if (hasAt && !hasColon) {
    // bare email address
    if (!EMAIL_RE.test(raw)) return null;
    return { raw, target: "mailto:" + raw, len: j - i + 1 };
  }
  // scheme URL: require a valid scheme prefix
  if (!SCHEME_PREFIX_RE.test(raw)) return null;
  return { raw, target: raw, len: j - i + 1 };
}

const EMAIL_RE = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const SCHEME_PREFIX_RE = /^[a-zA-Z][a-zA-Z0-9+.-]{1,31}:/;

function renderInline(text, refs, stats) {
  // Fast path: plain prose with no markup triggers at all.
  let hasTrigger = false;
  for (let k = 0; k < text.length; k++) {
    const c = text[k];
    if (c === "`" || c === "[" || c === "<" || c === "&" || c === "!" ||
      c === "\\" || c === "]") {
      hasTrigger = true;
      break;
    }
  }
  if (!hasTrigger) {
    return safeText(text);
  }

  const san = new HtmlSanitizer(stats);
  const s = text;
  const n = s.length;
  let i = 0;
  let runStart = 0;

  const flushRun = (end) => {
    if (runStart < end) san.text(s.slice(runStart, end));
  };

  while (i < n) {
    const c = s[i];
    // inline code spans
    if (c === "`") {
      let k = i;
      while (k < n && s[k] === "`") k++;
      const tickLen = k - i;
      const close = s.indexOf(s.slice(i, k), k); // reuse existing run, no alloc
      if (close !== -1) {
        flushRun(i);
        let code = s.slice(k, close);
        if (code.length >= 2 && code[0] === " " && code[code.length - 1] === " " &&
          code.trim() !== "") {
          code = code.slice(1, -1);
        }
        san.out.push("<code>" + safeText(code) + "</code>");
        i = close + tickLen;
        runStart = i;
        continue;
      }
    }
    // backslash escape
    if (c === "\\" && i + 1 < n && isEscapable(s[i + 1])) {
      flushRun(i);
      san.text(s[i + 1]);
      i += 2;
      runStart = i;
      continue;
    }
    // autolink <url> / <email> — takes precedence over raw HTML when the
    // angle brackets contain a valid URL/email rather than a tag name
    if (c === "<") {
      const am = scanAutolink(s, i);
      if (am) {
        flushRun(i);
        const safe = sanitizeUrl(am.target, false);
        if (safe === null) {
          stats.droppedUrls++;
        } else {
          const label = am.raw.indexOf("&") === -1
            ? safeText(am.raw)
            : safeText(decodeEntities(am.raw));
          san.out.push(`<a href="${escapeHtml(safe)}" rel="noopener noreferrer">${label}</a>`);
        }
        i += am.len;
        runStart = i;
        continue;
      }
    }
    // raw HTML / comments
    if (c === "<") {
      flushRun(i); // must flush while skip-state is still current
      const next = san.markup(s, i);
      i = next;
      runStart = i;
      continue;
    }
    // images and links
    if (c === "!" && s[i + 1] === "[") {
      const close = findClosingBracket(s, i + 1);
      if (close !== -1) {
        const alt = s.slice(i + 2, close);
        let dest;
        let j = close + 1;
        let matched = false;
        if (s[j] === "(") {
          const p = parseDest(s, j);
          if (p) { dest = p.dest; j = p.next; matched = true; }
        } else if (s[j] === "[") {
          const rc = findClosingBracket(s, j);
          if (rc !== -1) {
            const id = s.slice(j + 1, rc).trim() || alt;
            dest = refs.get(id.toLowerCase());
            j = rc + 1;
            matched = true;
          }
        }
        if (matched) {
          flushRun(i);
          if (dest == null) {
            stats.droppedUrls++;
          } else {
            const safe = sanitizeUrl(dest, true);
            if (safe === null) {
              stats.droppedUrls++;
            } else {
              san.out.push(`<img src="${escapeHtml(safe)}" alt="${safeText(decodeEntities(alt))}"/>`);
            }
          }
          i = j;
          runStart = i;
          continue;
        }
      }
    }
    if (c === "[") {
      const close = findClosingBracket(s, i);
      if (close !== -1) {
        const label = s.slice(i + 1, close);
        let dest;
        let j = close + 1;
        let matched = false;
        if (s[j] === "(") {
          const p = parseDest(s, j);
          if (p) { dest = p.dest; j = p.next; matched = true; }
        } else if (s[j] === "[") {
          const rc = findClosingBracket(s, j);
          if (rc !== -1) {
            const id = s.slice(j + 1, rc).trim() || label;
            dest = refs.get(id.toLowerCase());
            j = rc + 1;
            matched = true;
          }
        } else if (refs.has(label.trim().toLowerCase())) {
          // collapsed/shortcut reference [r]
          dest = refs.get(label.trim().toLowerCase());
          j = close + 1;
          matched = true;
        }
        if (matched) {
          flushRun(i);
          if (dest == null) {
            stats.droppedUrls++;
            san.text(label);
          } else {
            const safe = sanitizeUrl(dest, false);
            if (safe === null) {
              stats.droppedUrls++;
              san.text(label);
            } else {
              let labelHtml;
              if (labelHasMarkup(label)) labelHtml = renderInline(label, refs, stats);
              else labelHtml = safeText(label);
              san.out.push(`<a href="${escapeHtml(safe)}" rel="noopener noreferrer">${labelHtml}</a>`);
            }
          }
          i = j;
          runStart = i;
          continue;
        }
      }
    }
    i++;
  }
  flushRun(n);
  return san.flush();
}

export function renderMarkdown(md) {
  const stats = { droppedTags: 0, droppedAttrs: 0, droppedUrls: 0 };
  const text = String(md);
  const lines = (text.indexOf("\r") === -1 ? text : text.replace(/\r\n?/g, "\n"))
    .split("\n");
  const refs = new Map();
  const out = [];

  // Pre-pass: collect reference definitions (they may appear after their uses),
  // ignoring anything inside fenced code blocks.
  (function collectRefs() {
    let fenced = false;
    let fCh = "";
    let fLen = 0;
    for (const line of lines) {
      if (fenced) {
        if (isFenceClose(line, fCh, fLen)) fenced = false;
        continue;
      }
      const fm = matchFence(line);
      if (fm) {
        fenced = true;
        fCh = fm.ch;
        fLen = fm.len;
        continue;
      }
      if (line[0] === "[" || (line[0] === " " && line.indexOf("[") <= 3)) {
        const rm = REFDEF_RE.exec(line);
        if (rm && !refs.has(rm[1].trim().toLowerCase())) {
          refs.set(rm[1].trim().toLowerCase(), rm[2]);
        }
      }
    }
  })();

  let inCode = false;
  let fenceCh = "";
  let fenceLen = 0;
  let codeBuf = null;

  for (const line of lines) {
    if (inCode) {
      if (isFenceClose(line, fenceCh, fenceLen)) {
        inCode = false;
        out.push(`<pre><code>${escapeCode(codeBuf.join("\n"))}</code></pre>`);
        codeBuf = null;
      } else {
        codeBuf.push(line);
      }
      continue;
    }
    const fm = matchFence(line);
    if (fm) {
      inCode = true;
      fenceCh = fm.ch;
      fenceLen = fm.len;
      codeBuf = [];
      continue;
    }
    if (isBlank(line)) continue;
    // reference definitions only start with "[" (after <=3 spaces)
    if (line[0] === "[" || (line[0] === " " && line.indexOf("[") <= 3)) {
      const rm = REFDEF_RE.exec(line);
      if (rm) {
        refs.set(rm[1].trim().toLowerCase(), rm[2]);
        continue;
      }
    }
    if (line[0] === "#" || (line[0] === " " && line.indexOf("#") <= 3)) {
      const hm = HEADING_RE.exec(line);
      if (hm) {
        const level = hm[1].length;
        const content = hm[2] || "";
        out.push(`<h${level}>${renderInline(content, refs, stats)}</h${level}>`);
        continue;
      }
    }
    out.push(`<p>${renderInline(line, refs, stats)}</p>`);
  }
  if (inCode) {
    out.push(`<pre><code>${escapeCode(codeBuf.join("\n"))}</code></pre>`);
  }
  return {
    ok: true,
    html: out.join("\n"),
    dropped_tags: stats.droppedTags,
    dropped_attrs: stats.droppedAttrs,
    dropped_urls: stats.droppedUrls,
  };
}

/* =========================================================================
 *  ESM lexical import extraction
 * ========================================================================= */

function keywordAt(src, i, word) {
  if (!src.startsWith(word, i)) return false;
  const after = i + word.length;
  if (after < src.length && isIdPart(src[after])) return false;
  const before = src[i - 1];
  if (before !== undefined && isIdPart(before)) return false;
  return true;
}

// Single linear-pass lexer. Returns [{ spec, type, line, col }] and the
// sourceMappingURL comment when present.
function extractImports(src) {
  const results = [];
  const n = src.length;
  let i = 0;
  let line = 1;
  let lastSignificant = "";
  const tplStack = []; // brace interpolation depth per template literal
  let sourceMappingURL = null;

  function skipLineComment() {
    const start = i;
    i += 2;
    while (i < n && src[i] !== "\n") i++;
    const body = src.slice(start, i);
    const m = /\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/.exec(body);
    if (m) sourceMappingURL = m[1];
  }
  function skipBlockComment() {
    i += 2;
    while (i < n && !(src[i] === "*" && src[i + 1] === "/")) {
      if (src[i] === "\n") line++;
      i++;
    }
    if (i < n) i += 2;
  }
  function readString(q) {
    i++; // opening quote
    while (i < n && src[i] !== q) {
      if (src[i] === "\\") i += 2;
      else {
        if (src[i] === "\n") line++;
        i++;
      }
    }
    if (i < n) i++;
  }

  while (i < n) {
    const c = src[i];
    if (c === "\n") { line++; i++; continue; }
    if (isSpace(c)) { i++; continue; }

    if (c === "/" && src[i + 1] === "/") { skipLineComment(); continue; }
    if (c === "/" && src[i + 1] === "*") { skipBlockComment(); continue; }
    if (c === '"' || c === "'") { readString(c); lastSignificant = "s"; continue; }

    if (c === "`") {
      tplStack.push(0);
      i++;
      while (i < n) {
        const ch = src[i];
        if (ch === "\\") { i += 2; continue; }
        if (ch === "`" && tplStack[tplStack.length - 1] === 0) {
          tplStack.pop();
          i++;
          break;
        }
        if (ch === "$" && src[i + 1] === "{") {
          tplStack[tplStack.length - 1]++;
          i += 2;
          let brace = 1;
          while (i < n && brace > 0) {
            const d = src[i];
            if (d === "{") brace++;
            else if (d === "}") brace--;
            else if (d === '"' || d === "'") { readString(d); continue; }
            else if (d === "`") {
              // nested template literal
              tplStack.push(0);
              i++;
              while (i < n) {
                const e = src[i];
                if (e === "\\") { i += 2; continue; }
                if (e === "`" && tplStack[tplStack.length - 1] === 0) {
                  tplStack.pop();
                  i++;
                  break;
                }
                if (e === "$" && src[i + 1] === "{") {
                  tplStack[tplStack.length - 1]++;
                  i += 2;
                  brace++;
                  continue;
                }
                if (e === "\n") line++;
                i++;
              }
              continue;
            }
            if (d === "\n") line++;
            i++;
          }
          tplStack[tplStack.length - 1]--;
          continue;
        }
        if (ch === "\n") line++;
        i++;
      }
      lastSignificant = "s";
      continue;
    }

    // regex literal vs division: track the preceding significant token
    if (c === "/") {
      const regexAllowed = lastSignificant === "" ||
        "([{,;:=+-*%&|^!~<>?".includes(lastSignificant) ||
        lastSignificant === "kw";
      if (regexAllowed) {
        i++;
        let inClass = false;
        while (i < n) {
          const d = src[i];
          if (d === "\\") { i += 2; continue; }
          if (d === "\n") break;
          if (d === "[") inClass = true;
          else if (d === "]") inClass = false;
          else if (d === "/" && !inClass) break;
          i++;
        }
        i++;
        while (i < n && isIdPart(src[i])) i++;
        lastSignificant = "s";
        continue;
      }
      i++;
      lastSignificant = "/";
      continue;
    }

    // dynamic import("x") / import(`x`) — statically analyzable forms only
    if (keywordAt(src, i, "import") && src[i + 6] === "(") {
      const specLine = line;
      let j = i + 7;
      // tolerate whitespace and comments between ( and the specifier
      while (j < src.length) {
        if (isSpace(src[j])) {
          if (src[j] === "\n") line++;
          j++;
        } else if (src[j] === "/" && src[j + 1] === "/") {
          j += 2;
          while (j < src.length && src[j] !== "\n") j++;
        } else if (src[j] === "/" && src[j + 1] === "*") {
          j += 2;
          while (j < src.length && !(src[j] === "*" && src[j + 1] === "/")) {
            if (src[j] === "\n") line++;
            j++;
          }
          j += 2;
        } else {
          break;
        }
      }
      if (src[j] === '"' || src[j] === "'") {
        const q = src[j++];
        const start = j;
        while (j < src.length && src[j] !== q) j++;
        const spec = src.slice(start, j);
        results.push({ spec, type: "dynamic", line: specLine, col: start + 1 });
        i = j + 1;
        lastSignificant = "s";
        continue;
      }
    }

    if (keywordAt(src, i, "import") || keywordAt(src, i, "export")) {
      const isImport = src[i] === "i";
      const kwLen = 6;
      const specLine = line;
      let j = i + kwLen;
      const skipWs = () => {
        while (j < n && isSpace(src[j])) {
          if (src[j] === "\n") line++;
          j++;
        }
      };
      skipWs();
      // side-effect form: import "x"
      if (isImport && (src[j] === '"' || src[j] === "'")) {
        const q = src[j++];
        const start = j;
        while (j < n && src[j] !== q) j++;
        results.push({ spec: src.slice(start, j), type: "static", line: specLine, col: start + 1 });
        i = j + 1;
        lastSignificant = "s";
        continue;
      }
      // Scan the clause for the terminating `from "spec"` or, for imports,
      // a bare string. Multiline clauses and braces are supported. Strings,
      // template literals and comments inside the clause cannot contain real
      // specifiers, so they are skipped. A semicolon/EOF aborts the statement.
      let foundFrom = false;
      let aborted = false;
      let braceDepth = 0;
      while (j < n) {
        const cc = src[j];
        if (cc === '"' || cc === "'") {
          // A string before any `from` ends the search (e.g. export const x = "..").
          if (!foundFrom) { aborted = true; break; }
          break; // specifier string after from
        }
        if (cc === "`") {
          // skip a whole template literal (with interpolation)
          const tplStart = j;
          const depthStack = [0];
          j++;
          while (j < n) {
            const e = src[j];
            if (e === "\\") { j += 2; continue; }
            if (e === "`" && depthStack[depthStack.length - 1] === 0) { j++; break; }
            if (e === "$" && src[j + 1] === "{") {
              depthStack[depthStack.length - 1]++;
              j += 2;
              continue;
            }
            if (e === "}" && depthStack[depthStack.length - 1] > 0) {
              depthStack[depthStack.length - 1]--;
            }
            if (e === "\n") line++;
            j++;
          }
          continue;
        }
        if (cc === "/" && src[j + 1] === "/") {
          j += 2;
          while (j < n && src[j] !== "\n") j++;
          continue;
        }
        if (cc === "/" && src[j + 1] === "*") {
          j += 2;
          while (j < n && !(src[j] === "*" && src[j + 1] === "/")) {
            if (src[j] === "\n") line++;
            j++;
          }
          j += 2;
          continue;
        }
        if (cc === ";") { aborted = true; break; }
        if (cc === "{") braceDepth++;
        else if (cc === "}") braceDepth = Math.max(0, braceDepth - 1);
        if (!foundFrom && braceDepth === 0 && keywordAt(src, j, "from")) {
          foundFrom = true;
          j += 4;
          skipWs();
          continue;
        }
        if (cc === "\n") line++;
        j++;
      }
      if (aborted || !foundFrom || j >= n) {
        i = j;
        lastSignificant = "kw";
        continue;
      }
      if (src[j] === '"' || src[j] === "'") {
        const q = src[j++];
        const start = j;
        while (j < n && src[j] !== q) j++;
        results.push({ spec: src.slice(start, j), type: "static", line: specLine, col: start + 1 });
        i = j + 1;
        lastSignificant = "s";
        continue;
      }
      i = j;
      lastSignificant = "kw";
      continue;
    }

    if (isIdStart(c)) {
      while (i < n && isIdPart(src[i])) i++;
      lastSignificant = "kw";
      continue;
    }
    i++;
    lastSignificant = c;
  }
  return { imports: results, sourceMappingURL };
}

/* =========================================================================
 *  Import map resolution & dependency graph
 * ========================================================================= */

function resolveImportMap(spec, moduleFile, impMap) {
  const scopes = impMap.scopes || {};
  let bestKey = "";
  for (const key of Object.keys(scopes)) {
    if (key === "") continue;
    if (moduleFile === key ||
      (key.endsWith("/") && moduleFile.startsWith(key))) {
      if (key.length > bestKey.length) bestKey = key;
    }
  }
  const scope = bestKey ? scopes[bestKey] : (scopes[""] || null);
  if (scope) {
    if (Object.prototype.hasOwnProperty.call(scope, spec)) return scope[spec];
    let prefix = "";
    for (const key of Object.keys(scope)) {
      if (key.endsWith("/") && spec.startsWith(key) && key.length > prefix.length) {
        prefix = key;
      }
    }
    if (prefix) return scope[prefix] + spec.slice(prefix.length);
  }
  const imports = impMap.imports || {};
  if (Object.prototype.hasOwnProperty.call(imports, spec)) return imports[spec];
  let prefix2 = "";
  for (const key of Object.keys(imports)) {
    if (key.endsWith("/") && spec.startsWith(key) && key.length > prefix2.length) {
      prefix2 = key;
    }
  }
  if (prefix2) return imports[prefix2] + spec.slice(prefix2.length);
  return spec;
}

const ORIGIN_RE = /^(https?:\/\/[^/]+)/i;

function enumerateCycles(graph, nodes) {
  const cycleSet = new Set();
  const sorted = nodes.slice().sort();
  for (const start of sorted) {
    const stack = [];
    const onStack = new Set();
    const dfs = (u) => {
      stack.push(u);
      onStack.add(u);
      const neighbors = Array.from(graph.get(u) || []).sort();
      for (const v of neighbors) {
        if (v < start) continue; // each elementary cycle reported at its minimum node
        if (v === start && stack.length > 0) {
          const cyc = stack.slice();
          let minIdx = 0;
          for (let k = 1; k < cyc.length; k++) if (cyc[k] < cyc[minIdx]) minIdx = k;
          const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
          cycleSet.add(rotated.join(" -> "));
        } else if (!onStack.has(v)) {
          dfs(v);
        }
      }
      stack.pop();
      onStack.delete(u);
    };
    dfs(start);
    if (cycleSet.size > 10000) break;
  }
  return Array.from(cycleSet).sort();
}

/* =========================================================================
 *  SourceMap v3 reverse auditing
 * ========================================================================= */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_IDX = (() => {
  const m = new Int16Array(128).fill(-1);
  for (let k = 0; k < B64.length; k++) m[B64.charCodeAt(k)] = k;
  return m;
})();

function decodeVlqSegment(seg) {
  const values = [];
  let cur = 0;
  let shift = 0;
  for (let k = 0; k < seg.length; k++) {
    const digit = B64_IDX[seg.charCodeAt(k)];
    if (digit < 0) return null;
    const cont = digit & 32;
    cur |= (digit & 31) << shift;
    if (cont) {
      shift += 5;
    } else {
      const neg = cur & 1;
      const val = cur >> 1;
      values.push(neg ? -val : val);
      cur = 0;
      shift = 0;
    }
  }
  return values;
}

// Parse mappings into per-source sorted position lists:
// srcIdx -> [{ origLine, origCol, genLine, genCol }]
function parseMappings(mappings) {
  const bySource = new Map();
  const lines = mappings.split(";");
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  for (let genLine = 0; genLine < lines.length; genLine++) {
    const line = lines[genLine];
    if (!line) continue; // empty line: generated column resets, state persists
    const segments = line.split(",");
    let genCol = 0; // generated column resets on every line
    for (const seg of segments) {
      const vals = decodeVlqSegment(seg);
      if (!vals || vals.length < 4) continue;
      genCol += vals[0];
      srcIdx += vals[1];
      origLine += vals[2];
      origCol += vals[3];
      let list = bySource.get(srcIdx);
      if (!list) {
        list = [];
        bySource.set(srcIdx, list);
      }
      list.push({ origLine, origCol, genLine, genCol });
    }
  }
  for (const list of bySource.values()) {
    list.sort((a, b) => a.origLine - b.origLine || a.origCol - b.origCol);
  }
  return bySource;
}

const SECRET_PATTERNS = [
  /AKIA[0-9A-Z]{16}/g,
  /sk_live_[A-Za-z0-9]{12,}/g,
  /PRIVATE_KEY_[A-Za-z0-9]{8,}/g,
  /DB_PASSWORD\s*=\s*["'][^"']{6,}["']/g,
];

function findGeneratedPosition(list, line, col) {
  // greatest segment with orig position <= target
  let lo = 0;
  let hi = list.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const s = list[mid];
    if (s.origLine < line || (s.origLine === line && s.origCol <= col)) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  if (ans === -1) return null;
  return list[ans];
}

function auditSourceMap(mapObj, bundleName, findings) {
  const sources = mapObj.sources || [];
  const contents = mapObj.sourcesContent || [];
  let bySource;
  try {
    bySource = parseMappings(mapObj.mappings || "");
  } catch {
    return;
  }
  for (let si = 0; si < contents.length; si++) {
    const content = contents[si];
    if (typeof content !== "string") continue;
    const list = bySource.get(si);
    const lines = content.split("\n");
    for (let li = 0; li < lines.length; li++) {
      const lineText = lines[li];
      for (const re of SECRET_PATTERNS) {
        re.lastIndex = 0;
        let mm;
        while ((mm = re.exec(lineText)) !== null) {
          const secret = mm[0];
          const col0 = mm.index;
          let genLine = li + 1;
          let genCol = col0 + 1;
          if (list && list.length) {
            const pos = findGeneratedPosition(list, li, col0);
            if (pos) {
              genLine = pos.genLine + 1;
              genCol = pos.genCol + 1;
            }
          }
          const snippetStart = Math.max(0, col0 - 12);
          const snippetEnd = Math.min(lineText.length, col0 + secret.length + 12);
          findings.push({
            bundle: bundleName,
            source: sources[si] || `source[${si}]`,
            orig_line: li + 1,
            orig_col: col0 + 1,
            gen_line: genLine,
            gen_col: genCol,
            snippet: lineText.slice(snippetStart, snippetEnd),
          });
        }
      }
    }
  }
}

function loadMapObject(mapText) {
  const text = String(mapText).trim();
  if (text.startsWith("{")) return JSON.parse(text);
  // data:application/json;base64,... (or url-encoded) inline source map
  const m = /^data:application\/json[^,]*,/.exec(text);
  if (m) {
    const payload = text.slice(m[0].length);
    if (/base64/i.test(m[0])) return JSON.parse(Buffer.from(payload, "base64").toString("utf8"));
    return JSON.parse(decodeURIComponent(payload));
  }
  return JSON.parse(text);
}

/* =========================================================================
 *  Public audit entry point
 * ========================================================================= */

export function auditEsm(distDir) {
  const root = path.resolve(distDir);
  const files = [];
  (function walk(dir) {
    for (const name of fs.readdirSync(dir)) {
      const full = path.join(dir, name);
      let st;
      try { st = fs.statSync(full); } catch { continue; }
      if (st.isDirectory()) {
        walk(full);
      } else if (/\.(?:js|mjs)$/i.test(name)) {
        files.push(path.relative(root, full).split(path.sep).join("/"));
      }
    }
  })(root);
  files.sort();

  const impMapPath = path.join(root, "importmap.json");
  const impMap = fs.existsSync(impMapPath)
    ? JSON.parse(fs.readFileSync(impMapPath, "utf8"))
    : {};
  const allowed = new Set((impMap.allowedOrigins || []).map((o) => o.toLowerCase()));

  const envPath = path.join(root, "env-allowlist.json");
  const envLeaks = [];
  if (fs.existsSync(envPath)) {
    const env = JSON.parse(fs.readFileSync(envPath, "utf8"));
    const exposed = env.exposed || {};
    for (const key of Object.keys(exposed)) {
      if (!/^(?:PUBLIC_|VITE_)/.test(key)) envLeaks.push(key);
    }
    envLeaks.sort();
  }

  const externalFindings = [];
  const graph = new Map();
  const fileSet = new Set(files);
  const secretFindings = [];

  const resolveLocal = (fromFile, spec) => {
    if (!spec.startsWith("./") && !spec.startsWith("../") && spec[0] !== "/") return null;
    let rel;
    if (spec[0] === "/") rel = spec.slice(1);
    else rel = path.normalize(path.join(path.dirname(fromFile), spec)).split(path.sep).join("/");
    const candidates = [rel, `${rel}.js`, `${rel}.mjs`, `${rel}/index.js`, `${rel}/index.mjs`];
    for (const cand of candidates) {
      if (fileSet.has(cand)) return cand;
    }
    return null;
  };

  for (const f of files) {
    const src = fs.readFileSync(path.join(root, f), "utf8");
    const { imports, sourceMappingURL } = extractImports(src);
    graph.set(f, new Set());
    const seenSpecs = new Set();
    for (const imp of imports) {
      const key = `${imp.type}:${imp.spec}`;
      if (seenSpecs.has(key)) continue;
      seenSpecs.add(key);
      const resolved = resolveImportMap(imp.spec, f, impMap);
      const om = ORIGIN_RE.exec(resolved);
      if (om) {
        if (!allowed.has(om[1].toLowerCase())) {
          externalFindings.push({ from: f, spec: imp.spec, resolved });
        }
        continue;
      }
      const local = resolveLocal(f, resolved);
      if (local) graph.get(f).add(local);
    }
    // SourceMap audit: external file (relative, query params allowed) or inline
    if (sourceMappingURL) {
      let mapText = null;
      if (sourceMappingURL.startsWith("data:")) {
        mapText = sourceMappingURL;
      } else {
        const cleanUrl = sourceMappingURL.split("?")[0].split("#")[0];
        const mapPath = path.resolve(path.dirname(path.join(root, f)), cleanUrl);
        if (mapPath.startsWith(root) && fs.existsSync(mapPath)) {
          mapText = fs.readFileSync(mapPath, "utf8");
        }
      }
      if (mapText) {
        try {
          auditSourceMap(loadMapObject(mapText), f, secretFindings);
        } catch {
          /* malformed map: ignored */
        }
      }
    }
  }

  externalFindings.sort((a, b) =>
    a.from.localeCompare(b.from) || a.spec.localeCompare(b.spec));
  secretFindings.sort((a, b) =>
    a.bundle.localeCompare(b.bundle) || a.source.localeCompare(b.source) ||
    a.orig_line - b.orig_line || a.orig_col - b.orig_col);

  const cycles = enumerateCycles(graph, files);

  return {
    ok: true,
    files_scanned: files.length,
    cycles,
    unauthorized_externals: externalFindings,
    env_leaks: envLeaks,
    secret_findings: secretFindings,
  };
}

function runBench() {
  const t0 = performance.now();
  const mdChunk =
    "# Title\n" +
    "See [ok](https://example.com/docs) and [bad](javascript:alert(1)) and " +
    "<script>alert(1)</script>, ![img](x\"><script>1</script>) and " +
    "````\n``\n<code>\n````\n" +
    "[ref][x] <java\x00script:alert(1)> and [e][r].\n\n" +
    "[x]: https://example.org\n[r]: JaVaScRiPt:alert(1)\n";
  const bigMd = mdChunk.repeat(2000);
  let r1 = renderMarkdown(bigMd);
  for (let k = 0; k < 14; k++) r1 = renderMarkdown(bigMd);

  // ESM adversarial workload: comments/strings, dynamic imports, cycles
  const tmp = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), "mdg-bench-"));
  try {
    const jsChunk =
      "// import 'fake-comment';\n" +
      "const s = \"import 'fake-string'\";\n" +
      "/* export {x} from 'fake-block'; */\n" +
      "import {a} from 'pkg/a';\n" +
      "export const b = 1;\n" +
      "const p = import('pkg/dyn');\n" +
      "const re = /import\\s+'x'/;\n" +
      "import './rel.mjs';\n";
    for (let k = 0; k < 24; k++) {
      fs.writeFileSync(path.join(tmp, `m${k}.mjs`), jsChunk.repeat(20));
    }
    fs.writeFileSync(path.join(tmp, "importmap.json"), JSON.stringify({
      imports: {
        "pkg/": "https://cdn.test/pkg/",
        "pkg/dyn": "https://cdn.test/pkg/dyn.js",
      },
      scopes: {
        "": { "pkg/a": "https://cdn.test/pkg/a.js" },
      },
      allowedOrigins: ["https://cdn.test"],
    }));
    fs.writeFileSync(path.join(tmp, "env-allowlist.json"), JSON.stringify({
      exposed: { PUBLIC_OK: "1", SECRET_TOKEN: "x", VITE_API: "y", INTERNAL_KEY: "z" },
    }));
    let r2;
    for (let k = 0; k < 12; k++) r2 = auditEsm(tmp);
    var auditRef = r2;
  } finally {
    try {
      fs.rmSync(tmp, { recursive: true, force: true });
    } catch {
      /* sandboxed environments may forbid temp-dir removal */
    }
  }

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
    html_len: r1.html.length,
    cycles: auditRef.cycles.length,
    externals: auditRef.unauthorized_externals.length,
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const [cmd, arg] = process.argv.slice(2);
  if (cmd === "render") {
    console.log(JSON.stringify(renderMarkdown(fs.readFileSync(arg, "utf8"))));
  } else if (cmd === "esmaudit") {
    console.log(JSON.stringify(auditEsm(arg)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    process.exit(2);
  }
}
