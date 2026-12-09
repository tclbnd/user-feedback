// mdguard: anti-mutation Markdown rendering + ESM/ImportMap/SourceMap audit
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

/* ================= 1. entity decoding / HTML escaping ================= */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", semi: ";", equals: "=", num: "#", hash: "#", percnt: "%",
  commat: "@", excl: "!", quest: "?", sol: "/", bsol: "\\", lpar: "(",
  rpar: ")", lbrack: "[", rbrack: "]", lbrace: "{", rbrace: "}",
  tab: "\t", newline: "\n", cr: "\r", space: " ",
  copy: "©", reg: "®", trade: "™", deg: "°",
  plus: "+", times: "×", divide: "÷",
  hellip: "…", middot: "·", bull: "•", sect: "§",
  para: "¶", laquo: "«", raquo: "»", darr: "↓",
  uarr: "↑", larr: "←", rarr: "→", harr: "↔",
  euro: "€", pound: "£", cent: "¢", yen: "¥",
  curren: "¤", fnof: "ƒ", ordm: "º", ordf: "ª",
  micro: "µ", macr: "¯", acute: "´", cedil: "¸",
  uml: "¨", szlig: "ß",
  agrave: "à", aacute: "á", acirc: "â", atilde: "ã",
  auml: "ä", aring: "å", aelig: "æ", ccedil: "ç",
  egrave: "è", eacute: "é", ecirc: "ê", euml: "ë",
  igrave: "ì", iacute: "í", icirc: "î", iuml: "ï",
  eth: "ð", ntilde: "ñ", ograve: "ò", oacute: "ó",
  ocirc: "ô", otilde: "õ", ouml: "ö", oslash: "ø",
  ugrave: "ù", uacute: "ú", ucirc: "û", uuml: "ü",
  yacute: "ý", thorn: "þ", yuml: "ÿ",
  Agrave: "À", Aacute: "Á", Acirc: "Â", Atilde: "Ã",
  Auml: "Ä", Aring: "Å", AElig: "Æ", Ccedil: "Ç",
  Egrave: "È", Eacute: "É", Ecirc: "Ê", Euml: "Ë",
  Igrave: "Ì", Iacute: "Í", Icirc: "Î", Iuml: "Ï",
  ETH: "Ð", Ntilde: "Ñ", Ograve: "Ò", Oacute: "Ó",
  Ocirc: "Ô", Otilde: "Õ", Ouml: "Ö", Oslash: "Ø",
  Ugrave: "Ù", Uacute: "Ú", Ucirc: "Û", Uuml: "Ü",
  Yacute: "Ý", THORN: "Þ", Yuml: "Ÿ",
  ndash: "–", mdash: "—", lsquo: "‘", rsquo: "’",
  ldquo: "“", rdquo: "”", sbquo: "‚", bdquo: "„",
  dagger: "†", Dagger: "‡", prime: "′", Prime: "″",
  frasl: "⁄", oline: "‾", brvbar: "¦", iexcl: "¡",
  iquest: "¿", sup1: "¹", sup2: "²", sup3: "³",
  frac14: "¼", frac12: "½", frac34: "¾",
  not: "¬", shy: "­", hyphen: "‐", dash: "‐",
  vert: "‖", Vert: "‖", bar: "‖", brkbar: "‖",
  forall: "∀", part: "∂", exist: "∃", empty: "∅",
  nabla: "∇", isin: "∈", notin: "∉", ni: "∋",
  prod: "∏", sum: "∑", lowast: "∗", radic: "√",
  prop: "∝", infin: "∞", ang: "∠", and: "∧",
  or: "∨", cap: "∩", cup: "∪", int: "∫", there4: "∴",
  sim: "∼", cong: "≅", asymp: "≈", ne: "≠",
  equiv: "≡", le: "≤", ge: "≥", sub: "⊂", sup: "⊃",
  nsub: "⊄", sube: "⊆", supe: "⊇", oplus: "⊕",
  otimes: "⊗", perp: "⊥", sdot: "⋅",
  alpha: "α", beta: "β", gamma: "γ", delta: "δ",
  epsilon: "ε", zeta: "ζ", eta: "η", theta: "θ",
  iota: "ι", kappa: "κ", lambda: "λ", mu: "μ",
  nu: "ν", xi: "ξ", omicron: "ο", pi: "π",
  rho: "ρ", sigmaf: "ς", tau: "τ", upsilon: "υ",
  phi: "φ", chi: "χ", psi: "ψ", omega: "ω",
  Alpha: "Α", Beta: "Β", Gamma: "Γ", Delta: "Δ",
  Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π",
  Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  oe: "œ", OElig: "Œ", scaron: "š", Scaron: "Š",
  zwnj: "‌", zwj: "‍", lrm: "‎", rlm: "‏",
  emsp: " ", ensp: " ", thinsp: " ",
};

function codePointToString(cp) {
  if (!Number.isInteger(cp) || cp < 0 || cp > 0x10FFFF) return "";
  if (cp >= 0xD800 && cp <= 0xDFFF) return "";
  if (cp <= 0xFFFF) return String.fromCharCode(cp);
  const v = cp - 0x10000;
  return String.fromCharCode(0xD800 + (v >> 10), 0xDC00 + (v & 0x3FF));
}

// scan one entity at position i; return decoded char + consumed length, or null
function decodeEntityAt(input, i) {
  const n = input.length;
  if (input[i + 1] === "#") {
    let j = i + 2;
    let hex = false;
    if (input[j] === "x" || input[j] === "X") { hex = true; j++; }
    const start = j;
    while (j < n && j - start < 8) {
      const c = input[j];
      if (hex ? !/[0-9a-fA-F]/.test(c) : !/[0-9]/.test(c)) break;
      j++;
    }
    if (j > start) {
      const body = input.slice(start, j);
      const cp = hex ? parseInt(body, 16) : parseInt(body, 10);
      if (input[j] === ";") j++;
      if (Number.isNaN(cp) || cp > 0x10FFFF) {
        return { text: "", len: j - i };
      }
      return { text: codePointToString(cp), len: j - i };
    }
    return null;
  }
  let j = i + 1;
  const nameStart = j;
  while (j < n && j - nameStart < 31 && /[a-zA-Z0-9]/.test(input[j])) j++;
  if (j > nameStart && input[j] === ";") {
    const name = input.slice(nameStart, j);
    if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, name)) {
      return { text: NAMED_ENTITIES[name], len: j + 1 - i };
    }
  }
  return null;
}

function decodeEntities(input) {
  let out = "";
  let i = 0;
  const n = input.length;
  while (i < n) {
    const ch = input[i];
    if (ch !== "&") { out += ch; i++; continue; }
    const ent = decodeEntityAt(input, i);
    if (ent) { out += ent.text; i += ent.len; continue; }
    out += ch;
    i++;
  }
  return out;
}

function escapeHtml(s) {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "&") out += "&amp;";
    else if (c === "<") out += "&lt;";
    else if (c === ">") out += "&gt;";
    else if (c === '"') out += "&quot;";
    else if (c === "'") out += "&#39;";
    else out += c;
  }
  return out;
}

/* ================= 2. URL sanitization ================= */

const SENSITIVE_NAMES = new Set([
  "window", "document", "location", "body", "forms", "scripts", "cookie",
  "domain", "parent", "top", "self", "defaultview", "createelement",
  "getelementbyid", "__proto__", "prototype", "constructor",
]);

const SAFE_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);
const IMAGE_DATA_RE = /^data:image\/(png|jpeg|gif|webp);base64,[a-z0-9+/=\s]+$/i;

function stripControlChars(s) {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c <= 0x20 || c === 0x7f) continue;
    out += s[i];
  }
  return out;
}

function unescapeBackslashes(s) {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" && i + 1 < s.length) { i++; out += s[i]; }
    else out += s[i];
  }
  return out;
}

function normalizeUrl(raw, isImage) {
  let u = raw.trim();
  if (u.length >= 2 && u[0] === "<" && u[u.length - 1] === ">") {
    u = u.slice(1, -1);
  }
  u = unescapeBackslashes(u);
  u = decodeEntities(u);
  u = stripControlChars(u);
  if (!u) return null;
  if (isImage && IMAGE_DATA_RE.test(u)) return u;
  const schemeM = /^([a-z][a-z0-9+.-]*):/i.exec(u);
  if (schemeM) {
    const proto = schemeM[1].toLowerCase() + ":";
    if (!SAFE_PROTOCOLS.has(proto)) return null;
    if (proto === "mailto:") {
      return /^mailto:[^\s]+@[^\s]+$/i.test(u) ? u : null;
    }
    return u;
  }
  if (u.startsWith("//")) return null;
  if (u.startsWith("#")) {
    if (SENSITIVE_NAMES.has(u.slice(1).toLowerCase())) return null;
    return u;
  }
  if (u.startsWith("?")) return u;
  if (u.startsWith("/") || u.startsWith("./") || u.startsWith("../") ||
      u === "." || u === "..") {
    return u;
  }
  if (/^[a-z0-9._~!$&'()*+,;=@%-]+(?:[/?#][^\s]*)?$/i.test(u)) return u;
  return null;
}

/* ================= 3. inline HTML tokenizer ================= */

const VALID_TAG_NAME = /^[a-zA-Z][a-zA-Z0-9-]*/;

function tokenizeHtmlAt(src, i) {
  const n = src.length;
  if (src.startsWith("<!--", i)) {
    let mutated = false;
    let end = src.indexOf("-->", i + 4);
    const alt = src.indexOf("--!>", i + 4);
    if (alt >= 0 && (end < 0 || alt < end)) { end = alt; mutated = true; }
    if (end < 0) {
      return { tok: { kind: "comment" }, len: n - i };
    }
    return {
      tok: { kind: "comment" },
      len: end + (mutated ? 5 : 3) - i,
    };
  }
  if (src.startsWith("<![CDATA[", i)) {
    const end = src.indexOf("]]>", i + 9);
    const stop = end < 0 ? n : end + 3;
    return { tok: { kind: "cdata" }, len: stop - i };
  }
  if (src.startsWith("<!", i) || src.startsWith("<?", i)) {
    const end = src.indexOf(">", i);
    const stop = end < 0 ? n : end + 1;
    return { tok: { kind: "decl" }, len: stop - i };
  }
  let m;
  if (src.startsWith("</", i)) {
    m = VALID_TAG_NAME.exec(src.slice(i + 2));
    if (!m) return null;
    const name = m[0].toLowerCase();
    let j = i + 2 + m[0].length;
    while (j < n && src[j] !== ">") j++;
    const len = (j < n ? j + 1 : n) - i;
    return { tok: { kind: "close", name }, len };
  }
  m = VALID_TAG_NAME.exec(src.slice(i + 1));
  if (!m) return null;
  const name = m[0].toLowerCase();
  let j = i + 1 + m[0].length;
  const attrs = [];
  let selfClose = false;
  while (j < n) {
    while (j < n && /\s/.test(src[j])) j++;
    if (j >= n) break;
    if (src[j] === ">") { j++; break; }
    if (src[j] === "/" && j + 1 < n && src[j + 1] === ">") {
      selfClose = true; j += 2; break;
    }
    if (src[j] === "/") { j++; continue; }
    const am = /^[a-zA-Z_:][-a-zA-Z0-9_:.]*/.exec(src.slice(j));
    if (!am) { j++; continue; }
    const aname = am[0].toLowerCase();
    j += am[0].length;
    let aval = "";
    let hasValue = false;
    while (j < n && /\s/.test(src[j])) j++;
    if (src[j] === "=") {
      hasValue = true;
      j++;
      while (j < n && /\s/.test(src[j])) j++;
      if (src[j] === '"' || src[j] === "'") {
        const q = src[j]; j++;
        const start = j;
        while (j < n && src[j] !== q) j++;
        aval = src.slice(start, j);
        if (j < n) j++;
      } else {
        const start = j;
        while (j < n && !/\s/.test(src[j]) && src[j] !== ">") j++;
        aval = src.slice(start, j);
      }
    }
    attrs.push({ name: aname, value: decodeEntities(aval), hasValue });
  }
  return { tok: { kind: "open", name, attrs, selfClose }, len: j - i };
}

/* ============= 4. inline markdown parser (node tree) ============= */

const counters = { dropped_tags: 0, dropped_attrs: 0, dropped_urls: 0 };

const ESCAPABLE = new Set([
  "\\", "`", "*", "_", "{", "}", "[", "]", "(", ")", "#", "+", "-",
  ".", "!", "<", ">", "~", "|", '"', "'", "/", "=", ":", "@",
]);

function parseLinkDestination(src, i) {
  const n = src.length;
  let j = i;
  while (j < n && /\s/.test(src[j])) j++;
  if (src[j] === "<") {
    const start = j + 1;
    j++;
    while (j < n && src[j] !== ">") {
      if (src[j] === "\\") j++;
      j++;
    }
    const dest = src.slice(start, j);
    if (j < n) j++;
    while (j < n && /\s/.test(src[j])) j++;
    return { dest, next: j };
  }
  const start = j;
  let paren = 0;
  while (j < n) {
    const ch = src[j];
    if (ch === "\\") { j += 2; continue; }
    if (ch === "(") paren++;
    else if (ch === ")") {
      if (paren === 0) break;
      paren--;
    } else if (/\s/.test(ch)) {
      // whitespace only tolerated while nested inside parentheses
      if (paren === 0) break;
    }
    j++;
  }
  return { dest: src.slice(start, j), next: j };
}

function parseLinkOrImage(src, i, refs, depth, isImage) {
  const n = src.length;
  const labelOpen = i + (isImage ? 2 : 1);
  // label may not contain a raw (unescaped) closing bracket;
  // cap nesting so pathological bracket storms stay linear
  let labelClose = -1;
  {
    let d = 0;
    for (let p = labelOpen - 1; p < n; p++) {
      const ch = src[p];
      if (ch === "\\") { p++; continue; }
      if (ch === "[") {
        d++;
        if (d > 32) break;
      } else if (ch === "]") {
        d--;
        if (d === 0) { labelClose = p; break; }
      }
    }
  }
  if (labelClose < 0 || labelClose === labelOpen) return null;
  let j = labelClose + 1;
  let dest = null;
  let refLabel = null;

  if (src[j] === "(") {
    const r = parseLinkDestination(src, j + 1);
    j = r.next;
    while (j < n && /\s/.test(src[j])) j++;
    if (src[j] === '"' || src[j] === "'") {
      const q = src[j]; j++;
      while (j < n && src[j] !== q) { if (src[j] === "\\") j++; j++; }
      j++;
      while (j < n && /\s/.test(src[j])) j++;
    } else if (src[j] === "(") {
      j++;
      while (j < n && src[j] !== ")") { if (src[j] === "\\") j++; j++; }
      j++;
      while (j < n && /\s/.test(src[j])) j++;
    }
    if (src[j] !== ")") return null;
    dest = r.dest;
    j++;
  } else if (src[j] === "[") {
    let close = -1;
    {
      let d = 0;
      for (let p = j; p < n; p++) {
        const ch = src[p];
        if (ch === "\\") { p++; continue; }
        if (ch === "[") {
          d++;
          if (d > 32) break;
        } else if (ch === "]") {
          d--;
          if (d === 0) { close = p; break; }
        }
      }
    }
    if (close < 0) return null;
    refLabel = src.slice(j + 1, close).trim();
    j = close + 1;
  } else {
    refLabel = src.slice(labelOpen, labelClose).trim();
  }

  const labelText = src.slice(labelOpen, labelClose);
  if (/[\]\[]/.test(labelText)) return null;

  if (dest === null) {
    const key = (refLabel || labelText).trim().toLowerCase();
    const def = refs[key];
    if (!def) return null;
    dest = def;
  }

  const safe = normalizeUrl(dest, isImage);
  if (!safe) {
    counters.dropped_urls++;
    if (isImage) {
      return {
        node: { t: "text", v: labelText ? decodeEntities(labelText) : "" },
        next: j,
      };
    }
    return {
      node: { t: "span", children: parseInline(labelText, refs, depth + 1) },
      next: j,
    };
  }

  if (isImage) {
    const alt = labelText.replace(/\\(.)/g, "$1");
    return { node: { t: "img", url: safe, alt }, next: j };
  }
  return {
    node: { t: "a", url: safe,
            children: parseInline(labelText, refs, depth + 1) },
    next: j,
  };
}

function parseInline(src, refs, depth) {
  const nodes = [];
  const n = src.length;
  let i = 0;
  let textBuf = "";
  const flush = () => {
    if (textBuf) { nodes.push({ t: "text", v: textBuf }); textBuf = ""; }
  };

  while (i < n) {
    const c = src[i];

    if (c === "\\" && i + 1 < n && ESCAPABLE.has(src[i + 1])) {
      textBuf += src[i + 1]; i += 2; continue;
    }
    if (c === "&") {
      const ent = decodeEntityAt(src, i);
      if (ent) {
        textBuf += ent.text;
        i += ent.len;
        continue;
      }
      textBuf += c; i++; continue;
    }
    if (c === "`") {
      let k = 0;
      while (i + k < n && src[i + k] === "`") k++;
      const close = src.indexOf("`".repeat(k), i + k);
      if (close >= 0) {
        flush();
        let content = src.slice(i + k, close).replace(/\r?\n/g, " ");
        if (content.length > 1 && content.startsWith(" ") &&
            content.endsWith(" ") && !/^ +$/.test(content)) {
          content = content.slice(1, -1);
        }
        nodes.push({ t: "code", v: content });
        i = close + k;
        continue;
      }
      textBuf += c; i++; continue;
    }
    if (c === "!" && src[i + 1] === "[") {
      const parsed = parseLinkOrImage(src, i, refs, depth, true);
      if (parsed) { flush(); nodes.push(parsed.node); i = parsed.next; continue; }
      textBuf += c; i++; continue;
    }
    if (c === "[") {
      const parsed = parseLinkOrImage(src, i, refs, depth, false);
      if (parsed) { flush(); nodes.push(parsed.node); i = parsed.next; continue; }
      textBuf += c; i++; continue;
    }
    if (c === "<") {
      const am = /^<([^<>\s]+)>/.exec(src.slice(i, i + 500));
      if (am) {
        const inner = am[1];
        let url = null;
        let isEmail = false;
        if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(inner)) {
          url = inner;
        } else if (/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(inner)) {
          url = "mailto:" + inner; isEmail = true;
        }
        if (url) {
          const safe = normalizeUrl(decodeEntities(url), false);
          flush();
          if (safe) {
            const label = isEmail ? inner : safe;
            nodes.push({ t: "a", url: safe,
                         children: [{ t: "text", v: label }] });
          } else {
            counters.dropped_urls++;
            nodes.push({ t: "text", v: decodeEntities(inner) });
          }
          i += am[0].length;
          continue;
        }
      }
      const ht = tokenizeHtmlAt(src, i);
      if (ht) { flush(); nodes.push({ t: "raw", tok: ht.tok }); i += ht.len; continue; }
      textBuf += c; i++; continue;
    }
    if ((c === "*" || c === "_" || c === "~") && depth < 10) {
      let mark = c;
      if (c === "~" && src[i + 1] !== "~") { textBuf += c; i++; continue; }
      if (c === "~") mark = "~~";
      else if (src[i + 1] === c) mark = c + c;
      const closeIdx = src.indexOf(mark, i + mark.length);
      if (closeIdx > i + mark.length) {
        flush();
        const inner = src.slice(i + mark.length, closeIdx);
        const kind = mark === "~~" ? "del" : mark.length === 2 ? "strong" : "em";
        nodes.push({ t: kind, children: parseInline(inner, refs, depth + 1) });
        i = closeIdx + mark.length;
        continue;
      }
      textBuf += c; i++; continue;
    }
    if (c === "\n") {
      if (textBuf.endsWith("  ")) {
        textBuf = textBuf.slice(0, -2);
        flush();
        nodes.push({ t: "br" });
      } else {
        textBuf += "\n";
      }
      i++; continue;
    }
    textBuf += c;
    i++;
  }
  flush();
  return nodes;
}

/* ================= 5. block parsing ================= */

const REF_DEF_RE =
  /^\s{0,3}\[([^\[\]]+)\]:\s*[ \t]*(?:<([^>\n]+)>|(\S+))[ \t]*(?:(?:"[^"]*"|'[^']*'|\([^)]*\))[ \t]*)?$/;
const HEADING_RE = /^\s{0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*#*[ \t]*$/;
const FENCE_RE = /^\s{0,3}(`{3,}|~{3,})([^\n]*)$/;

function parseBlocks(md) {
  const lines = md.replace(/\r\n?/g, "\n").split("\n");
  const refs = Object.create(null);
  const blocks = [];
  let para = [];
  let k = 0;

  // pre-pass: gather all reference-style link definitions first
  for (const line of lines) {
    const rm0 = REF_DEF_RE.exec(line);
    if (rm0) {
      const key = rm0[1].trim().toLowerCase();
      if (!Object.prototype.hasOwnProperty.call(refs, key)) {
        refs[key] = (rm0[2] !== undefined ? rm0[2] : rm0[3] || "").trim();
      }
    }
  }

  const flushPara = () => {
    if (para.length) {
      blocks.push({ type: "para", nodes: parseInline(para.join("\n"), refs, 0) });
      para = [];
    }
  };

  while (k < lines.length) {
    const line = lines[k];
    const fm = FENCE_RE.exec(line);
    if (fm) {
      const fence = fm[1];
      const ch = fence[0];
      const len = fence.length;
      const info = fm[2];
      if (ch === "`" && info.includes("`")) {
        para.push(line); k++; continue;
      }
      flushPara();
      const buf = [];
      k++;
      while (k < lines.length) {
        const l = lines[k];
        const cm = /^\s{0,3}(`{3,}|~{3,})[ \t]*$/.exec(l);
        if (cm && cm[1][0] === ch && cm[1].length >= len) { k++; break; }
        buf.push(l);
        k++;
      }
      blocks.push({ type: "fence", text: buf.join("\n") });
      continue;
    }
    if (!line.trim()) { flushPara(); k++; continue; }
    if (REF_DEF_RE.test(line)) { k++; continue; }
    const hm = HEADING_RE.exec(line);
    if (hm) {
      flushPara();
      const level = hm[1].length;
      const content = (hm[2] || "").trim();
      blocks.push({ type: "heading", level,
                    nodes: parseInline(content, refs, 0) });
      k++;
      continue;
    }
    para.push(line);
    k++;
  }
  flushPara();
  return blocks;
}

/* ============ 6. document-level HTML sanitization ============ */

const ALLOWED_TAGS = new Set([
  "b", "strong", "i", "em", "code", "del", "s", "sub", "sup", "br", "hr",
  "span", "a", "img",
]);
const VOID_TAGS = new Set(["br", "hr", "img"]);
const DANGEROUS_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math", "form",
  "input", "button", "select", "textarea", "template", "noscript", "title",
  "xmp", "details", "meta", "link", "base",
]);
const MAX_DEPTH = 64;

function serializeNodes(nodes, ctx) {
  let out = "";
  for (const node of nodes) {
    if (ctx.skipStack.length > 0) {
      if (node.t === "raw") {
        const tk = node.tok;
        if (tk.kind === "open" && DANGEROUS_TAGS.has(tk.name)) {
          ctx.skipStack.push(tk.name);
        } else if (tk.kind === "close") {
          const top = ctx.skipStack[ctx.skipStack.length - 1];
          if (top === tk.name) ctx.skipStack.pop();
        }
      }
      continue;
    }
    out += serializeNode(node, ctx);
  }
  return out;
}

function serializeNode(node, ctx) {
  switch (node.t) {
    case "text":
      return escapeHtml(node.v);
    case "code":
      return "<code>" + escapeHtml(node.v) + "</code>";
    case "br":
      return "<br/>";
    case "span":
      return serializeNodes(node.children, ctx);
    case "img":
      // url already validated by the markdown parser
      return '<img src="' + escapeHtml(node.url) + '" alt="' +
             escapeHtml(node.alt || "") + '"/>';
    case "a": {
      // url already validated by the markdown parser
      ctx.depth++;
      const inner = serializeNodes(node.children, ctx);
      ctx.depth--;
      return '<a href="' + escapeHtml(node.url) +
             '" rel="noopener noreferrer">' + inner + "</a>";
    }
    case "strong":
    case "em":
    case "del":
      ctx.depth++;
      const inner = serializeNodes(node.children, ctx);
      ctx.depth--;
      return "<" + node.t + ">" + inner + "</" + node.t + ">";
    case "raw":
      return serializeRaw(node.tok, ctx);
    default:
      return "";
  }
}

function serializeRaw(tok, ctx) {
  if (tok.kind === "comment" || tok.kind === "cdata" || tok.kind === "decl") {
    return "";
  }
  if (tok.kind === "close") {
    if (DANGEROUS_TAGS.has(tok.name)) {
      const top = ctx.skipStack[ctx.skipStack.length - 1];
      if (top === tok.name) ctx.skipStack.pop();
      return "";
    }
    const idx = ctx.stack.lastIndexOf(tok.name);
    if (idx >= 0) {
      let out = "";
      while (ctx.stack.length > idx) {
        const t = ctx.stack.pop();
        if (!VOID_TAGS.has(t)) out += "</" + t + ">";
      }
      return out;
    }
    return "";
  }
  if (DANGEROUS_TAGS.has(tok.name)) {
    counters.dropped_tags++;
    ctx.skipStack.push(tok.name);
    return "";
  }
  if (!ALLOWED_TAGS.has(tok.name)) {
    counters.dropped_tags++;
    return "";
  }
  if (ctx.depth >= MAX_DEPTH) {
    counters.dropped_tags++;
    return "";
  }
  const seen = new Set();
  let attrStr = "";
  for (const a of tok.attrs) {
    if (seen.has(a.name)) { counters.dropped_attrs++; continue; }
    seen.add(a.name);
    if (a.name.startsWith("on")) { counters.dropped_attrs++; continue; }
    if (a.name === "id" &&
        SENSITIVE_NAMES.has((a.value || "").toLowerCase())) {
      counters.dropped_attrs++; continue;
    }
    if ((a.name === "href" || a.name === "src") && a.hasValue) {
      const safe = normalizeUrl(a.value, a.name === "src");
      if (!safe) {
        counters.dropped_urls++;
        counters.dropped_attrs++;
        continue;
      }
      attrStr += " " + a.name + '="' + escapeHtml(safe) + '"';
      continue;
    }
    if (a.hasValue) {
      attrStr += " " + a.name + '="' + escapeHtml(a.value) + '"';
    } else {
      attrStr += " " + a.name;
    }
  }
  if (tok.name === "a") attrStr += ' rel="noopener noreferrer"';
  if (tok.selfClose || VOID_TAGS.has(tok.name)) {
    return "<" + tok.name + attrStr + "/>";
  }
  ctx.depth++;
  ctx.stack.push(tok.name);
  return "<" + tok.name + attrStr + ">";
}

function renderDocument(blocks) {
  const ctx = { stack: [], skipStack: [], depth: 0 };
  let out = "";
  const closeAll = () => {
    while (ctx.stack.length) {
      const t = ctx.stack.pop();
      if (!VOID_TAGS.has(t)) out += "</" + t + ">";
    }
  };
  for (const blk of blocks) {
    if (blk.type === "fence") {
      closeAll();
      ctx.skipStack.length = 0;
      ctx.depth = 0;
      out += "<pre><code>" + escapeHtml(blk.text) + "</code></pre>\n";
      continue;
    }
    if (blk.type === "heading") {
      closeAll();
      ctx.skipStack.length = 0;
      ctx.depth = 0;
      out += "<h" + blk.level + ">";
      out += serializeNodes(blk.nodes, ctx);
      closeAll();
      ctx.skipStack.length = 0;
      out += "</h" + blk.level + ">\n";
      continue;
    }
    out += "<p>";
    out += serializeNodes(blk.nodes, ctx);
    closeAll();
    // keep skipping across paragraph boundaries while a dangerous subtree is open
    if (ctx.skipStack.length === 0) ctx.depth = 0;
    out += "</p>\n";
  }
  closeAll();
  return out.replace(/\n+$/, "");
}

export function renderMarkdown(md) {
  counters.dropped_tags = 0;
  counters.dropped_attrs = 0;
  counters.dropped_urls = 0;
  const blocks = parseBlocks(md);
  const html = renderDocument(blocks);
  return {
    ok: true,
    html,
    dropped_tags: counters.dropped_tags,
    dropped_attrs: counters.dropped_attrs,
    dropped_urls: counters.dropped_urls,
  };
}

/* ============ 7. ESM lexical tokenizer / import extraction ============ */

function isIdChar(ch) { return /[A-Za-z0-9_$]/.test(ch); }

// decide whether the "/" at position p begins a regex (operand position)
// rather than being a division operator (which follows a value)
function expectOperand(src, p) {
  let j = p - 1;
  while (j >= 0 && /\s/.test(src[j])) j--;
  if (j < 0) return true;
  const ch = src[j];
  if (/[A-Za-z0-9_$)\]]/.test(ch)) {
    if (/[A-Za-z_$]/.test(ch)) {
      let s = j;
      while (s > 0 && isIdChar(src[s - 1])) s--;
      const word = src.slice(s, j + 1);
      return ["return", "typeof", "case", "in", "of", "instanceof", "delete",
              "void", "do", "else", "yield", "await", "new"].includes(word);
    }
    if (ch === ")") {
      // walk back across the balanced (...) group to its controlling keyword
      let depth = 1;
      let k = j - 1;
      while (k >= 0 && depth > 0) {
        if (src[k] === ")") depth++;
        else if (src[k] === "(") depth--;
        k--;
      }
      while (k >= 0 && /\s/.test(src[k])) k--;
      if (k >= 0 && /[A-Za-z_$]/.test(src[k])) {
        const e = k + 1;
        while (k > 0 && isIdChar(src[k - 1])) k--;
        const word = src.slice(k, e);
        if (["if", "while", "for", "switch", "with", "catch"].includes(word)) {
          return true;
        }
      }
      return false;
    }
    return false;
  }
  return true;
}

function extractImports(src) {
  const results = [];
  const n = src.length;
  let i = 0;
  const stack = []; // "template" | {type:"expr", depth}

  const skipWsComments = (p) => {
    while (p < n) {
      if (/\s/.test(src[p])) { p++; continue; }
      if (src[p] === "/" && src[p + 1] === "/") {
        p += 2;
        while (p < n && src[p] !== "\n") p++;
        continue;
      }
      if (src[p] === "/" && src[p + 1] === "*") {
        p += 2;
        const e = src.indexOf("*/", p);
        p = e < 0 ? n : e + 2;
        continue;
      }
      break;
    }
    return p;
  };

  const readString = (p) => {
    if (src[p] !== '"' && src[p] !== "'" && src[p] !== "`") return null;
    const q = src[p];
    p++;
    let val = "";
    while (p < n && src[p] !== q) {
      if (src[p] === "\\") {
        val += (p + 1 < n ? src[p + 1] : "");
        p += 2; continue;
      }
      val += src[p]; p++;
    }
    if (p < n) p++;
    return { value: val, next: p };
  };

  const scanImportExport = (p, word) => {
    let q = skipWsComments(p);
    if (word === "import" && src[q] === "(") {
      q = skipWsComments(q + 1);
      const s = readString(q);
      if (s) results.push({ spec: s.value, dyn: true });
      return;
    }
    if (src[q] === '"' || src[q] === "'" || src[q] === "`") {
      const s = readString(q);
      if (s) results.push({ spec: s.value, dyn: false });
      return;
    }
    let guard = q;
    let depth = 0;
    let newlines = 0;
    while (guard < n) {
      const ch = src[guard];
      if (ch === ";" && depth === 0) break;
      if (ch === "\n") {
        if (depth === 0) {
          if (++newlines > 3) break;
        }
      }
      if (ch === "{" || ch === "(" || ch === "[") depth++;
      else if (ch === "}" || ch === ")" || ch === "]") {
        if (depth === 0) break;
        depth--;
      }
      if (/[A-Za-z_$]/.test(ch) && (guard === 0 || !isIdChar(src[guard - 1]))) {
        let e = guard;
        while (e < n && isIdChar(src[e])) e++;
        const w = src.slice(guard, e);
        if (w === "from" && depth >= 0) {
          const q2 = skipWsComments(e);
          const s = readString(q2);
          if (s) results.push({ spec: s.value, dyn: false });
          return;
        }
        guard = e;
        continue;
      }
      guard++;
    }
  };

  while (i < n) {
    const c = src[i];
    if (c === "/" && src[i + 1] === "/") {
      i += 2;
      while (i < n && src[i] !== "\n") i++;
      continue;
    }
    if (c === "/" && src[i + 1] === "*") {
      i += 2;
      const e = src.indexOf("*/", i);
      i = e < 0 ? n : e + 2;
      continue;
    }
    // regex literal: a slash in operand position (after operators, keywords,
    // opening brackets, commas, etc.); division follows values/identifiers
    if (c === "/" && expectOperand(src, i)) {
      i++;
      let inClass = false;
      while (i < n) {
        const t = src[i];
        if (t === "\\") { i += 2; continue; }
        if (t === "[") inClass = true;
        else if (t === "]") inClass = false;
        else if (t === "/" && !inClass) { i++; break; }
        else if (t === "\n") break;
        i++;
      }
      while (i < n && /[a-z]/.test(src[i])) i++; // flags
      continue;
    }
    if (c === '"' || c === "'") {
      i++;
      while (i < n && src[i] !== c) { if (src[i] === "\\") i++; i++; }
      i++;
      continue;
    }
    if (c === "`") {
      stack.push("template");
      i++;
      let done = false;
      while (i < n && !done) {
        const t = src[i];
        if (t === "\\") { i += 2; continue; }
        if (t === "`") { stack.pop(); i++; done = true; break; }
        if (t === "$" && src[i + 1] === "{") {
          stack.push({ type: "expr", depth: 1 });
          i += 2;
          done = true;
          break;
        }
        i++;
      }
      continue;
    }
    const top = stack[stack.length - 1];
    if (top && typeof top === "object" && top.type === "expr") {
      if (c === "{") { top.depth++; i++; continue; }
      if (c === "}") {
        top.depth--;
        if (top.depth === 0) {
          stack.pop();
          i++;
          stack.push("template");
          let resume = true;
          while (resume && i < n) {
            const t = src[i];
            if (t === "\\") { i += 2; continue; }
            if (t === "`") { stack.pop(); i++; resume = false; break; }
            if (t === "$" && src[i + 1] === "{") {
              stack.push({ type: "expr", depth: 1 });
              i += 2;
              resume = false;
              break;
            }
            i++;
          }
        } else i++;
        continue;
      }
    }
    if (/[A-Za-z_$]/.test(c) && (i === 0 || !isIdChar(src[i - 1]))) {
      let e = i;
      while (e < n && isIdChar(src[e])) e++;
      const word = src.slice(i, e);
      if (word === "import" || word === "export") {
        let q = e;
        while (q < n && /\s/.test(src[q])) q++;
        if (word === "import" && src[q] === "." && src[q + 1] === "m") {
          i = e;
          continue;
        }
        scanImportExport(e, word);
        i = e;
        continue;
      }
      i = e;
      continue;
    }
    i++;
  }
  return results;
}

/* ============ 8. ImportMap resolution & dependency graph ============ */

function resolveWithMap(table, spec) {
  if (!table) return null;
  if (Object.prototype.hasOwnProperty.call(table, spec)) return table[spec];
  let bestKey = null;
  for (const key of Object.keys(table)) {
    if (key.endsWith("/") && spec.startsWith(key)) {
      if (bestKey === null || key.length > bestKey.length) bestKey = key;
    }
  }
  if (bestKey !== null) return table[bestKey] + spec.slice(bestKey.length);
  return null;
}

function resolveImport(spec, moduleRel, impMap) {
  const modulePath = "/" + moduleRel.split(path.sep).join("/");
  if (impMap.scopes) {
    const scopeKeys = Object.keys(impMap.scopes)
      .filter((k) => modulePath === k || modulePath.startsWith(k))
      .sort((a, b) => b.length - a.length);
    for (const key of scopeKeys) {
      const r = resolveWithMap(impMap.scopes[key], spec);
      if (r !== null && r !== undefined) return r;
    }
  }
  const r = resolveWithMap(impMap.imports, spec);
  if (r !== null && r !== undefined) return r;
  return spec;
}

function walkJs(dir) {
  const out = [];
  const walk = (d) => {
    for (const ent of fs.readdirSync(d, { withFileTypes: true })) {
      const full = path.join(d, ent.name);
      if (ent.isDirectory()) walk(full);
      else if (/\.(?:js|mjs)$/i.test(ent.name)) out.push(full);
    }
  };
  walk(dir);
  return out.sort();
}

function resolveLocalFile(baseDir, spec, fileSet) {
  const cand = path.normalize(path.join(baseDir, spec));
  const tries = [cand, cand + ".js", cand + ".mjs",
                 path.join(cand, "index.js"), path.join(cand, "index.mjs")];
  for (const t of tries) {
    if (fileSet.has(t)) return t;
  }
  return null;
}

export function auditEsm(distDir) {
  const root = path.resolve(distDir);
  const absFiles = walkJs(root);
  const fileSet = new Set(absFiles);
  const relOf = (f) => path.relative(root, f).split(path.sep).join("/");

  const impMapPath = path.join(root, "importmap.json");
  const impMap = fs.existsSync(impMapPath)
    ? JSON.parse(fs.readFileSync(impMapPath, "utf8")) : {};
  const allowed = new Set((impMap.allowedOrigins || []).map((s) => s.toLowerCase()));

  const envPath = path.join(root, "env-allowlist.json");
  const envLeaks = [];
  if (fs.existsSync(envPath)) {
    const env = JSON.parse(fs.readFileSync(envPath, "utf8"));
    const exposed = env.exposed || {};
    for (const key of Object.keys(exposed)) {
      if (!key.startsWith("PUBLIC_") && !key.startsWith("VITE_")) envLeaks.push(key);
    }
    envLeaks.sort();
  }

  const graph = new Map();
  const externalFindings = [];

  for (const file of absFiles) {
    const rel = relOf(file);
    const src = fs.readFileSync(file, "utf8");
    const imps = extractImports(src);
    const locals = new Set();
    for (const imp of imps) {
      const resolved = resolveImport(imp.spec, rel, impMap);
      if (/^https?:\/\//i.test(resolved)) {
        const originM = /^(https?:\/\/[^/]+)/i.exec(resolved);
        if (!originM) continue;
        const origin = originM[1].toLowerCase();
        if (!allowed.has(origin)) {
          externalFindings.push({ from: rel, spec: imp.spec, resolved });
        }
        continue;
      }
      if (imp.spec.startsWith("./") || imp.spec.startsWith("../") ||
          imp.spec.startsWith("/")) {
        const base = imp.spec.startsWith("/") ? root : path.dirname(file);
        const lf = resolveLocalFile(base, imp.spec, fileSet);
        if (lf) locals.add(relOf(lf));
      }
    }
    graph.set(rel, locals);
  }

  const WHITE = 0, GRAY = 1, BLACK = 2;
  const color = new Map();
  for (const f of graph.keys()) color.set(f, WHITE);
  const cycleSet = new Set();

  for (const start of graph.keys()) {
    if (color.get(start) !== WHITE) continue;
    const stack = [{ node: start, iter: graph.get(start)[Symbol.iterator]() }];
    color.set(start, GRAY);
    while (stack.length) {
      const top = stack[stack.length - 1];
      const nxt = top.iter.next();
      if (nxt.done) { color.set(top.node, BLACK); stack.pop(); continue; }
      const nb = nxt.value;
      if (nb === top.node) {
        cycleSet.add(nb + " -> " + nb);
        continue;
      }
      const cc = color.get(nb);
      if (cc === GRAY) {
        const idx = stack.findIndex((s) => s.node === nb);
        const nodes = stack.slice(idx).map((s) => s.node);
        const minVal = nodes.slice().sort()[0];
        const minPos = nodes.indexOf(minVal);
        const rotated = nodes.slice(minPos).concat(nodes.slice(0, minPos));
        cycleSet.add(rotated.join(" -> "));
      } else if (cc === WHITE) {
        color.set(nb, GRAY);
        stack.push({ node: nb, iter: graph.get(nb)[Symbol.iterator]() });
      }
    }
  }
  const cycles = Array.from(cycleSet).sort();
  externalFindings.sort((a, b) =>
    (a.from + "|" + a.spec).localeCompare(b.from + "|" + b.spec));

  const secretFindings = [];
  for (const file of absFiles) {
    for (const f of scanSourceMaps(file, root)) secretFindings.push(f);
  }

  return {
    ok: true,
    files_scanned: absFiles.length,
    cycles,
    unauthorized_externals: externalFindings,
    env_leaks: envLeaks,
    secret_findings: secretFindings,
  };
}

/* ============ 9. SourceMap v3 VLQ reverse audit ============ */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_IDX = (() => {
  const m = new Map();
  for (let i = 0; i < B64.length; i++) m.set(B64[i], i);
  return m;
})();

function decodeVlqSegment(str, posRef) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    const digit = B64_IDX.get(str[posRef.i++]);
    if (digit === undefined) return null;
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  } while (continuation);
  const neg = result & 1;
  result >>= 1;
  return neg ? -result : result;
}

const SECRET_PATTERNS = [
  /AKIA[0-9A-Z]{16}/g,
  /sk_live_[A-Za-z0-9]{12,}/g,
  /PRIVATE_KEY_[A-Za-z0-9]{8,}/g,
  /DB_PASSWORD\s*=\s*["'][^"']{6,}["']/g,
];

function lineStartsOf(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i++) {
    if (text[i] === "\n") starts.push(i + 1);
  }
  return starts;
}

function positionOf(index, starts) {
  let lo = 0, hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= index) lo = mid;
    else hi = mid - 1;
  }
  return { line: lo, col: index - starts[lo] };
}

function parseMappings(mappings) {
  const perSource = new Map();
  let genLine = 0;
  let genCol = 0;
  let srcIdx = 0, srcLine = 0, srcCol = 0;
  const lines = mappings.split(";");
  for (const line of lines) {
    genCol = 0;
    if (line) {
      const segs = line.split(",");
      for (const seg of segs) {
        const pos = { i: 0 };
        const fields = [];
        let ok = true;
        while (pos.i < seg.length) {
          const v = decodeVlqSegment(seg, pos);
          if (v === null) { ok = false; break; }
          fields.push(v);
        }
        if (!ok || !fields.length) continue;
        genCol += fields[0];
        if (fields.length >= 4) {
          srcIdx += fields[1];
          srcLine += fields[2];
          srcCol += fields[3];
          let arr = perSource.get(srcIdx);
          if (!arr) { arr = []; perSource.set(srcIdx, arr); }
          arr.push({ genLine, genCol, origLine: srcLine, origCol: srcCol });
        }
      }
    }
    genLine++;
  }
  return perSource;
}

function findGenerated(segments, ml, mc) {
  let best = null;
  for (const s of segments) {
    if (s.origLine < ml || (s.origLine === ml && s.origCol <= mc)) {
      best = s;
    } else if (s.origLine > ml) {
      break;
    }
  }
  return best || segments[0];
}

function scanSourceMaps(bundleFile, root) {
  const findings = [];
  const src = fs.readFileSync(bundleFile, "utf8");
  const relBundle = path.relative(root, bundleFile).split(path.sep).join("/");
  const re = /\/[/*][#@]\s*sourceMappingURL=(\S+)/g;
  const maps = [];
  let m;
  while ((m = re.exec(src)) !== null) {
    // strip a trailing block-comment terminator if present
    const ref = m[1].replace(/\*+\/$/, "").trim();
    let mapObj = null;
    if (ref.startsWith("data:")) {
      const b64m = /^data:application\/json[^,]*;base64,([\s\S]*)$/.exec(ref);
      if (b64m) {
        try { mapObj = JSON.parse(Buffer.from(b64m[1], "base64").toString("utf8")); }
        catch { mapObj = null; }
      } else {
        const plain = /^data:application\/json[^,]*,(.*)$/s.exec(ref);
        if (plain) {
          try { mapObj = JSON.parse(decodeURIComponent(plain[1])); }
          catch { mapObj = null; }
        }
      }
    } else {
      const clean = ref.split("?")[0].split("#")[0];
      const p = path.resolve(path.dirname(bundleFile), clean);
      if (fs.existsSync(p)) {
        try { mapObj = JSON.parse(fs.readFileSync(p, "utf8")); }
        catch { mapObj = null; }
      }
    }
    if (mapObj && mapObj.version === 3) maps.push(mapObj);
  }
  const seenKeys = new Set();

  for (const map of maps) {
    const sources = map.sources || [];
    const contents = map.sourcesContent || [];
    const perSource = parseMappings(map.mappings || "");
    for (let si = 0; si < sources.length; si++) {
      const content = contents[si];
      if (typeof content !== "string") continue;
      const segments = perSource.get(si) || [];
      const starts = lineStartsOf(content);
      for (const pat of SECRET_PATTERNS) {
        pat.lastIndex = 0;
        let mm;
        while ((mm = pat.exec(content)) !== null) {
          const pos = positionOf(mm.index, starts);
          let gl = pos.line, gc = pos.col;
          if (segments.length) {
            const s = findGenerated(segments, pos.line, pos.col);
            if (s) { gl = s.genLine; gc = s.genCol; }
          }
          const key = relBundle + "|" + sources[si] + "|" +
                      (pos.line + 1) + "|" + (pos.col + 1) + "|" + mm[0];
          if (seenKeys.has(key)) continue;
          seenKeys.add(key);
          findings.push({
            bundle: relBundle,
            source: sources[si],
            orig_line: pos.line + 1,
            orig_col: pos.col + 1,
            gen_line: gl + 1,
            gen_col: gc + 1,
            snippet: mm[0],
          });
        }
      }
    }
  }
  findings.sort((a, b) => {
    const ka = a.bundle + "|" + a.source + "|" + a.orig_line + "|" + a.orig_col;
    const kb = b.bundle + "|" + b.source + "|" + b.orig_line + "|" + b.orig_col;
    return ka.localeCompare(kb);
  });
  return findings;
}

/* ================= 10. benchmark ================= */

function encodeVlq(value) {
  let v = value < 0 ? ((-value) << 1) | 1 : (value << 1);
  let out = "";
  do {
    let digit = v & 31;
    v >>= 5;
    if (v > 0) digit |= 32;
    out += B64[digit];
  } while (v > 0);
  return out;
}

function buildSimpleMappings(content) {
  const count = content.split("\n").length;
  const mapLines = [];
  for (let l = 0; l < count; l++) {
    const srcLineDelta = l === 0 ? 0 : 1;
    mapLines.push(encodeVlq(0) + encodeVlq(0) +
                  encodeVlq(srcLineDelta) + encodeVlq(0));
  }
  return mapLines.join(";");
}

export function runBench() {
  if (global.gc) global.gc();
  const t0 = performance.now();

  const mdChunk = [
    "# Title <script>alert(1)</script>",
    "See [ok](https://example.com/a?x=1) and [bad](javascript:alert(1))",
    "and [ent](https&colon;\\/\\/evil.test/x) and <https://good.test/p>.",
    "![i](javascript:alert(1)) ![ok](data:image/png;base64,QUJDREVGRw==)",
    "[ref][x]",
    "[x]: https://ref.test/p",
    "```js",
    'const s = "<img src=x onerror=alert(1)>";',
    "```",
    "~~~",
    "<div>raw</div>",
    "~~~~",
    '<b onclick="x=1" id="cookie" class="c">bold</b> <x-foreign>t</x-foreign>',
    "<!-- mutated --!> text <svg><script>x</script></svg>",
    "[back](https://b.test/(path)) `code *span*`",
    "",
  ].join("\n");
  const bigMd = mdChunk.repeat(1500);
  let last = null;
  for (let k = 0; k < 8; k++) last = renderMarkdown(bigMd);

  const dir = fs.mkdtempSync(
    path.join(process.env.TMPDIR || os.tmpdir(), "mdg-bench-"));
  try {
    const trap = [
      '// import "fake-comment.mjs";',
      '/* import "fake-block.mjs" */',
      'const s = "import \'fake-string.mjs\'";',
      "const t = `import 'fake-tpl.mjs'`;",
      'import real from "./real.mjs";',
      'import { a } from "./util/helper.mjs";',
      'export { b } from "./reexport.mjs";',
      'const p = import("./dyn.mjs");',
      'import("https://cdn.evil.test/x.js");',
      "/* unterminated " + "x".repeat(2000),
      "(".repeat(4000) + ")".repeat(4000),
    ].join("\n");
    const files = {
      "app.mjs": trap,
      "real.mjs": 'import { h } from "./util/helper.mjs";\nimport "./app.mjs";\n',
      "dyn.mjs": 'import "./real.mjs";\n',
      "reexport.mjs": 'export {x} from "./real.mjs";\n',
    };
    fs.mkdirSync(path.join(dir, "util"));
    for (const [name, content] of Object.entries(files)) {
      fs.writeFileSync(path.join(dir, name), content);
    }
    fs.writeFileSync(path.join(dir, "util", "helper.mjs"),
      'import "../../app.mjs";\n');
    fs.writeFileSync(path.join(dir, "importmap.json"), JSON.stringify({
      imports: { "good/": "https://ok.test/pkg/", "evil": "https://cdn.evil.test/x.js" },
      scopes: { "/util/": { "evil": "https://ok.test/scoped.js" } },
      allowedOrigins: ["https://ok.test"],
    }));
    fs.writeFileSync(path.join(dir, "env-allowlist.json"), JSON.stringify({
      exposed: { PUBLIC_API: "1", VITE_KEY: "2", SECRET_TOKEN: "shh", INTERNAL_PASS: "pw" },
    }));
    const sourceContent = [
      "function auth() {",
      '  const k = "AKIAIOSFODNN7EXAMPLE";',
      '  const s = "sk_live_abcdefghijklmnopqrstuvwxyz";',
      '  const t = "PRIVATE_KEY_abcdefgh1234";',
      '  DB_PASSWORD = "supersecret123";',
      "}",
    ].join("\n");
    const map = {
      version: 3,
      sources: ["auth.js"],
      sourcesContent: [sourceContent],
      mappings: buildSimpleMappings(sourceContent),
    };
    fs.writeFileSync(path.join(dir, "auth.js"),
      "function auth(){var k=1;}\n//# sourceMappingURL=auth.js.map\n");
    fs.writeFileSync(path.join(dir, "auth.js.map"), JSON.stringify(map));

    let audit = null;
    for (let k = 0; k < 10; k++) audit = auditEsm(dir);
    const seconds = (performance.now() - t0) / 1000;
    const rss = process.memoryUsage().rss;
    return {
      ok: true,
      seconds: Number(seconds.toFixed(4)),
      max_rss: rss,
      max_rss_mib: Number((rss / 1048576).toFixed(2)),
      html_len: last.html.length,
      cycles: audit.cycles.length,
      externals: audit.unauthorized_externals.length,
      env_leaks: audit.env_leaks.length,
      secrets: audit.secret_findings.length,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/* ================= 11. CLI ================= */

if (process.argv[1] &&
    path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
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
