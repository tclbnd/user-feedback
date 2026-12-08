#!/usr/bin/env node
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/* ============================================================
 * Part 1: HTML entity decoding (multi-round, recursive-safe)
 * ========================================================== */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00A0",
  colon: ":", semi: ";", equals: "=", tab: "\t", newline: "\n",
  sol: "/", backslash: "\\", num: "#", dollar: "$", plus: "+",
  comma: ",", period: ".", hyphen: "-", lowline: "_", lpar: "(",
  rpar: ")", lbrack: "[", rbrack: "]", lbrace: "{", rbrace: "}",
  excl: "!", quest: "?", ast: "*", percnt: "%", copy: "\u00A9",
  reg: "\u00AE", trade: "\u2122", hellip: "\u2026", middot: "\u00B7", laquo: "\u00AB",
  raquo: "\u00BB", lsquo: "\u2018", rsquo: "\u2019", ldquo: "\u201C", rdquo: "\u201D",
};

const HEX_DIGIT = /[0-9a-fA-F]/;
const DEC_DIGIT = /[0-9]/;
const NAME_CHAR = /[a-zA-Z0-9]/;

function codePointToChar(cp) {
  if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff) || cp === 0x0b || cp < 0) {
    return "\uFFFD";
  }
  if (cp === 0) return "\uFFFD";
  return String.fromCodePoint(cp);
}

function decodeEntitiesOneRound(s) {
  let out = "";
  let i = 0;
  const n = s.length;
  while (i < n) {
    const amp = s.indexOf("&", i);
    if (amp === -1) {
      out += s.slice(i);
      break;
    }
    out += s.slice(i, amp);
    if (s.startsWith("&#", amp)) {
      let j = amp + 2;
      let hex = false;
      if (s[j] === "x" || s[j] === "X") {
        hex = true;
        j++;
      }
      const digitTest = hex ? HEX_DIGIT : DEC_DIGIT;
      let digits = "";
      while (j < n && digitTest.test(s[j])) {
        digits += s[j];
        j++;
      }
      if (digits.length === 0) {
        out += "&";
        i = amp + 1;
        continue;
      }
      if (s[j] === ";") j++;
      out += codePointToChar(parseInt(digits, hex ? 16 : 10));
      i = j;
      continue;
    }
    let j = amp + 1;
    let name = "";
    while (j < n && NAME_CHAR.test(s[j]) && name.length < 32) {
      name += s[j];
      j++;
    }
    const mapped = NAMED_ENTITIES[name.toLowerCase()];
    if (mapped !== undefined) {
      if (s[j] === ";") j++;
      out += mapped;
      i = j;
    } else {
      out += "&";
      i = amp + 1;
    }
  }
  return out;
}

function decodeEntities(s, maxRounds = 10) {
  let cur = s;
  for (let r = 0; r < maxRounds; r++) {
    const next = decodeEntitiesOneRound(cur);
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}

/* ============================================================
 * Part 2: HTML tokenizer (namespace / raw-text aware)
 * ========================================================== */

const RAWTEXT_TAGS = new Set(["script", "style", "xmp", "listing", "plaintext"]);
const WS = /[\s\n\r\t\f]/;
const NAME_START = /[a-zA-Z]/;
const NAME_CHAR_TAG = /[a-zA-Z0-9-]/;

function findRawClose(html, from, tagName) {
  // Linear, allocation-free case-insensitive search for </tagName followed by whitespace, / or >
  const needle = "</" + tagName;
  const len = needle.length;
  const limit = html.length - len;
  for (let pos = from; pos <= limit; pos++) {
    let k = 0;
    while (k < len) {
      const a = html.charCodeAt(pos + k);
      const b = needle.charCodeAt(k);
      if (a !== b && a + 32 !== b) break;
      k++;
    }
    if (k === len) {
      const c = html[pos + len];
      if (c === undefined || c === ">" || c === "/" || WS.test(c)) return pos;
    }
  }
  return -1;
}

function parseOpenTag(html, start) {
  const n = html.length;
  let i = start + 1;
  let name = "";
  while (i < n && NAME_CHAR_TAG.test(html[i])) name += html[i];
  name = name.toLowerCase();
  const attrs = [];
  let selfClose = false;
  while (i < n) {
    while (i < n && WS.test(html[i])) i++;
    if (i >= n) break;
    const c = html[i];
    if (c === ">") {
      i++;
      break;
    }
    if (c === "/" && html[i + 1] === ">") {
      i += 2;
      selfClose = true;
      break;
    }
    if (c === "/") {
      i++;
      continue;
    }
    let aname = "";
    while (i < n && !WS.test(html[i]) && html[i] !== "/" && html[i] !== ">" && html[i] !== "=") {
      aname += html[i];
      i++;
    }
    aname = aname.toLowerCase();
    while (i < n && WS.test(html[i])) i++;
    let value = "";
    if (html[i] === "=") {
      i++;
      while (i < n && WS.test(html[i])) i++;
      const q = html[i];
      if (q === '"' || q === "'") {
        i++;
        const end = html.indexOf(q, i);
        if (end === -1) {
          value = html.slice(i);
          i = n;
        } else {
          value = html.slice(i, end);
          i = end + 1;
        }
      } else {
        let val = "";
        while (i < n && !WS.test(html[i]) && html[i] !== ">") {
          val += html[i];
          i++;
        }
        value = val;
      }
    }
    if (aname.length > 0) attrs.push({ name: aname, value });
  }
  return {
    token: { t: "open", name, valid: /^[a-z][a-z0-9-]*$/.test(name), attrs, selfClose },
    next: i,
  };
}

function tokenize(html) {
  const tokens = [];
  const n = html.length;
  let i = 0;
  let rawTag = null;
  while (i < n) {
    if (rawTag !== null) {
      if (rawTag === "plaintext") {
        tokens.push({ t: "text", v: html.slice(i) });
        i = n;
        continue;
      }
      const close = findRawClose(html, i, rawTag);
      if (close === -1) {
        tokens.push({ t: "text", v: html.slice(i) });
        i = n;
      } else {
        tokens.push({ t: "text", v: html.slice(i, close) });
        i = close;
      }
      rawTag = null;
      continue;
    }
    const lt = html.indexOf("<", i);
    if (lt === -1) {
      tokens.push({ t: "text", v: html.slice(i) });
      break;
    }
    if (lt > i) tokens.push({ t: "text", v: html.slice(i, lt) });
    i = lt;
    const ch = html[i + 1];
    if (ch === "!") {
      if (html.startsWith("<!--", i)) {
        const end = html.indexOf("-->", i + 4);
        if (end === -1) {
          tokens.push({ t: "comment" });
          i = n;
        } else {
          tokens.push({ t: "comment" });
          i = end + 3;
        }
        continue;
      }
      const end = html.indexOf(">", i);
      if (/^<!doctype/i.test(html.slice(i, i + 9)) || html.startsWith("<![", i)) {
        tokens.push({ t: "doctype" });
      } else {
        tokens.push({ t: "comment" });
      }
      i = end === -1 ? n : end + 1;
      continue;
    }
    if (ch === "?") {
      const end = html.indexOf(">", i);
      tokens.push({ t: "pi" });
      i = end === -1 ? n : end + 1;
      continue;
    }
    if (ch === "/") {
      const end = html.indexOf(">", i);
      if (end === -1) {
        tokens.push({ t: "text", v: "<" });
        i++;
        continue;
      }
      const inner = html.slice(i + 2, end).trim();
      const sp = inner.search(/[\s/]/);
      const cname = (sp === -1 ? inner : inner.slice(0, sp)).toLowerCase();
      tokens.push({ t: "close", name: cname, valid: /^[a-z][a-z0-9-]*$/.test(cname) });
      i = end + 1;
      continue;
    }
    if (NAME_START.test(ch || "")) {
      const r = parseOpenTag(html, i);
      tokens.push(r.token);
      i = r.next;
      if (r.token.t === "open" && RAWTEXT_TAGS.has(r.token.name)) rawTag = r.token.name;
      continue;
    }
    tokens.push({ t: "text", v: "<" });
    i++;
  }
  return tokens;
}

/* ============================================================
 * Part 3: whitelist sanitizer with DOM-clobbering protection
 * ========================================================== */

const WHITELIST_TAGS = new Set([
  "div", "section", "article", "p", "span", "br", "hr", "b", "strong",
  "i", "em", "u", "ul", "ol", "li", "a", "img", "form", "label",
  "input", "select", "option", "button", "code", "pre", "table",
  "thead", "tbody", "tr", "th", "td",
  "h1", "h2", "h3", "h4", "h5", "h6",
]);

const DANGER_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math",
  "noscript", "template", "textarea", "title", "xmp", "listing", "plaintext",
]);

const VOID_TAGS = new Set(["br", "hr", "img", "input"]);

const GLOBAL_RESERVED = new Set([
  "location", "document", "window", "top", "parent", "self", "cookie",
  "domain", "body", "head", "scripts", "forms", "anchors", "images",
  "embeds", "links", "defaultview", "currentscript", "implementation",
  "url", "baseuri", "createelement", "getelementbyid", "constructor",
  "__proto__", "prototype", "tostring", "valueof",
]);

const FORM_RESERVED = new Set([
  "action", "submit", "reset", "method", "elements", "attributes",
  "nodename", "parentnode", "length",
]);

const ID_NAME_RE = /^[a-z][a-z0-9_-]{0,48}$/i;
const CLASS_RE = /^[a-zA-Z0-9_\- ]+$/;
const INPUT_TYPES = new Set([
  "text", "email", "number", "checkbox", "radio", "search",
  "url", "tel", "date", "submit",
]);
const BUTTON_TYPES = new Set(["button", "submit"]);
const URL_ATTRS = new Set(["href", "src", "action"]);

function escapeAttr(s) {
  let out = "";
  for (const ch of s) {
    if (ch === "&") out += "&amp;";
    else if (ch === "<") out += "&lt;";
    else if (ch === ">") out += "&gt;";
    else if (ch === '"') out += "&quot;";
    else out += ch;
  }
  return out;
}

function isUnsafeCodePoint(c) {
  // ASCII control chars (0x00-0x1f), space (0x20), DEL, BOM
  if (c <= 0x20 || c === 0x7f || c === 0xfeff) return true;
  // Unicode space separators and line/paragraph separators
  if (c >= 0x2000 && c <= 0x200a) return true;
  return c === 0xa0 || c === 0x2028 || c === 0x2029 || c === 0x202f ||
    c === 0x205f || c === 0x3000;
}

function normalizeUrlValue(raw) {
  const decoded = decodeEntities(raw);
  let out = "";
  for (const ch of decoded) {
    const c = ch.codePointAt(0);
    if (isUnsafeCodePoint(c)) continue;
    out += ch;
  }
  return out;
}

function safeUrl(raw) {
  const s = normalizeUrlValue(raw);
  if (s.length === 0) return null;
  if (s[0] === "/" && s[1] !== "/") return s;
  const m = /^([a-z][a-z0-9+.\-]*):/i.exec(s);
  if (!m) return null;
  const scheme = m[1].toLowerCase();
  if (scheme === "https" || scheme === "http" || scheme === "mailto") return s;
  return null;
}

function isSafeIdentifier(v) {
  return ID_NAME_RE.test(v) && !GLOBAL_RESERVED.has(v.toLowerCase());
}

function filterAttributes(tok, inForm, seenIds, counters) {
  const order = [];
  const groups = new Map();
  for (const a of tok.attrs) {
    let g = groups.get(a.name);
    if (g === undefined) {
      g = [];
      groups.set(a.name, g);
      order.push(a.name);
    }
    g.push(a.value);
  }
  const kept = [];
  for (const aname of order) {
    const values = groups.get(aname);
    const tag = tok.name;

    if (aname === "id") {
      const v = decodeEntities(values[0]);
      if (!isSafeIdentifier(v) || seenIds.has(v)) {
        counters.clobber++;
      } else {
        seenIds.add(v);
        kept.push(["id", v]);
      }
      continue;
    }

    if (aname === "name") {
      const v = decodeEntities(values[0]);
      const formReserved = inForm && tag !== "form" && FORM_RESERVED.has(v.toLowerCase());
      if (!isSafeIdentifier(v) || formReserved) {
        counters.clobber++;
      } else {
        kept.push(["name", v]);
      }
      continue;
    }

    if (aname === "for" && tag === "label") {
      const v = decodeEntities(values[0]);
      if (!isSafeIdentifier(v)) counters.clobber++;
      else kept.push(["for", v]);
      continue;
    }

    if (aname === "class") {
      const v = decodeEntities(values[0]);
      if (!CLASS_RE.test(v)) counters.xss++;
      else kept.push(["class", v]);
      continue;
    }

    if (URL_ATTRS.has(aname) &&
      ((aname === "href" && tag === "a") ||
       (aname === "src" && tag === "img") ||
       (aname === "action" && tag === "form"))) {
      let chosen = null;
      let dangerous = false;
      for (const raw of values) {
        const u = safeUrl(raw);
        if (u === null) {
          dangerous = true;
          break;
        }
        if (chosen === null) chosen = u;
      }
      if (dangerous) counters.xss++;
      else kept.push([aname, chosen]);
      continue;
    }

    if (aname === "type") {
      const v = decodeEntities(values[0]).toLowerCase();
      if (tag === "input") {
        if (!INPUT_TYPES.has(v)) counters.xss++;
        else kept.push(["type", v]);
        continue;
      }
      if (tag === "button") {
        if (!BUTTON_TYPES.has(v)) counters.xss++;
        else kept.push(["type", v]);
        continue;
      }
      counters.xss++;
      continue;
    }

    if (aname === "method" && tag === "form") {
      const v = decodeEntities(values[0]).toLowerCase();
      if (v !== "get" && v !== "post") counters.xss++;
      else kept.push(["method", v]);
      continue;
    }

    const freeTextAllowed =
      (aname === "title" && tag === "a") ||
      (aname === "alt" && tag === "img") ||
      ((aname === "value" || aname === "placeholder") && tag === "input") ||
      (aname === "value" && tag === "option");
    if (freeTextAllowed) {
      kept.push([aname, decodeEntities(values[0])]);
      continue;
    }

    // Any attribute not explicitly whitelisted (on*, style, srcdoc,
    // formaction, xlink:href, ping, autofocus, background, ...) is removed.
    counters.xss++;
  }
  return kept;
}

function cleanHtml(raw) {
  const tokens = tokenize(raw);
  const counters = { clobber: 0, xss: 0 };
  const seenIds = new Set();
  const skipStack = [];
  const tagStack = [];
  let formDepth = 0;
  let out = "";

  for (const tok of tokens) {
    if (skipStack.length > 0) {
      if (tok.t === "open" && DANGER_TAGS.has(tok.name)) {
        skipStack.push(tok.name);
      } else if (tok.t === "close" && DANGER_TAGS.has(tok.name) &&
        skipStack[skipStack.length - 1] === tok.name) {
        skipStack.pop();
      }
      continue;
    }

    if (tok.t === "text") {
      out += tok.v;
      continue;
    }
    if (tok.t === "comment" || tok.t === "pi") {
      counters.xss++;
      continue;
    }
    if (tok.t === "doctype") continue;

    if (tok.t === "close") {
      if (!tok.valid || !WHITELIST_TAGS.has(tok.name)) continue;
      const idx = tagStack.lastIndexOf(tok.name);
      if (idx !== -1) {
        while (tagStack.length > idx) {
          const nm = tagStack.pop();
          if (nm === "form") formDepth--;
          out += "</" + nm + ">";
        }
      }
      continue;
    }

    // open tag
    if (!tok.valid || !WHITELIST_TAGS.has(tok.name)) continue;
    if (DANGER_TAGS.has(tok.name)) {
      counters.xss++;
      skipStack.push(tok.name);
      continue;
    }

    if (tok.name === "form") formDepth++;
    const kept = filterAttributes(tok, formDepth > 0, seenIds, counters);
    let emitted = "<" + tok.name;
    for (const [k, v] of kept) emitted += " " + k + '="' + escapeAttr(v) + '"';
    if (VOID_TAGS.has(tok.name) || tok.selfClose) {
      emitted += ">";
    } else {
      emitted += ">";
      tagStack.push(tok.name);
    }
    out += emitted;
  }

  while (tagStack.length > 0) {
    const nm = tagStack.pop();
    if (nm === "form") formDepth--;
    out += "</" + nm + ">";
  }

  return {
    ok: true,
    html: out,
    blocked_clobber: counters.clobber,
    blocked_xss: counters.xss,
  };
}

/* ============================================================
 * Part 4: Vite manifest / dist audit
 * ========================================================== */

function walkFiles(dir) {
  const out = [];
  if (!fs.existsSync(dir)) return out;
  const stack = [dir];
  while (stack.length) {
    const cur = stack.pop();
    for (const ent of fs.readdirSync(cur, { withFileTypes: true })) {
      const full = path.join(cur, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else out.push(full);
    }
  }
  return out;
}

function relPosix(base, full) {
  return path.relative(base, full).split(path.sep).join("/");
}

function listAssets(distDir) {
  const assetsDir = path.join(distDir, "assets");
  return walkFiles(assetsDir)
    .filter((f) => /\.(?:m?js|css)$/.test(f))
    .map((f) => relPosix(distDir, f));
}

function cmpStr(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function cmpArray(a, b) {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i++) {
    const c = cmpStr(a[i], b[i]);
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

function findImportCycles(manifest) {
  const keys = Object.keys(manifest);
  const graph = new Map();
  for (const k of keys) {
    const ent = manifest[k];
    const imp = (ent && Array.isArray(ent.imports) ? ent.imports : [])
      .filter((d) => d !== k && Object.prototype.hasOwnProperty.call(manifest, d));
    graph.set(k, imp);
  }
  const nodes = keys.slice().sort();
  const seen = new Set();
  const cycles = [];
  for (const start of nodes) {
    const stack = [];
    const onStack = new Set();
    const dfs = (u) => {
      stack.push(u);
      onStack.add(u);
      for (const v of graph.get(u)) {
        if (cmpStr(v, start) < 0) continue;
        if (v === start) {
          const cyc = stack.concat([start]);
          const key = cyc.join("");
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cyc);
          }
        } else if (!onStack.has(v)) {
          dfs(v);
        }
      }
      onStack.delete(u);
      stack.pop();
    };
    dfs(start);
  }
  cycles.sort(cmpArray);
  return cycles;
}

/* ---------- source map VLQ decoding & secret locating ---------- */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_MAP = new Map(Array.from(B64_CHARS, (c, i) => [c, i]));
const SECRET_KINDS = ["aws_key", "github_token", "private_key", "bearer_secret"];

function decodeVlq(s, pos) {
  let result = 0;
  let shift = 0;
  let digit;
  do {
    digit = B64_MAP.get(s[pos]);
    if (digit === undefined) throw new Error("bad vlq");
    pos++;
    const cont = (digit & 32) !== 0;
    digit &= 31;
    result += digit << shift;
    shift += 5;
    if (!cont) break;
  } while (true);
  const neg = (result & 1) !== 0;
  result >>= 1;
  return [neg ? -result : result, pos];
}

function secretKind(name) {
  const lower = String(name).toLowerCase();
  for (const kind of SECRET_KINDS) {
    if (lower === kind || lower.includes(kind)) return kind;
  }
  return null;
}

function scanMappings(mappings, names, genFile, lineOffset, colOffset, sink) {
  const lines = mappings.split(";");
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < lines.length; li++) {
    let genCol = 0;
    const line = lines[li];
    if (!line) continue;
    const segs = line.split(",");
    for (const seg of segs) {
      if (!seg) continue;
      let q = 0;
      let d;
      [d, q] = decodeVlq(seg, q);
      genCol += d;
      let fields = 1;
      if (q < seg.length) {
        [d, q] = decodeVlq(seg, q);
        srcIdx += d;
        fields = 2;
        [d, q] = decodeVlq(seg, q);
        origLine += d;
        fields = 3;
        [d, q] = decodeVlq(seg, q);
        origCol += d;
        fields = 4;
        if (q < seg.length) {
          [d, q] = decodeVlq(seg, q);
          nameIdx += d;
          fields = 5;
        }
      }
      if (fields === 5) {
        const nm = names[nameIdx];
        if (nm !== undefined && nm !== null) {
          const kind = secretKind(nm);
          if (kind) {
            const genLine = lineOffset + li + 1;
            const genColOut = (li === 0 ? colOffset : 0) + genCol + 1;
            sink(genFile, genLine, genColOut, kind);
          }
        }
      }
    }
  }
}

function processSourceMap(mapObj, mapBaseDir, genFile, lineOffset, colOffset, sink) {
  if (mapObj && Array.isArray(mapObj.sections)) {
    for (const section of mapObj.sections) {
      const off = section.offset || { line: 0, column: 0 };
      if (section.map) {
        processSourceMap(section.map, mapBaseDir, genFile,
          lineOffset + off.line, colOffset + off.column, sink);
      } else if (typeof section.url === "string") {
        const p = path.resolve(mapBaseDir, section.url);
        if (fs.existsSync(p)) {
          const sub = JSON.parse(fs.readFileSync(p, "utf8"));
          processSourceMap(sub, path.dirname(p), genFile,
            lineOffset + off.line, colOffset + off.column, sink);
        }
      }
    }
    return;
  }
  if (mapObj && typeof mapObj.mappings === "string" && Array.isArray(mapObj.names)) {
    scanMappings(mapObj.mappings, mapObj.names, genFile, lineOffset, colOffset, sink);
  }
}

const DATA_MAP_RE = /^data:application\/json;(?:charset=[^;]+;)?base64,([A-Za-z0-9+/]+={0,2})$/;

function findSecretFindings(distDir) {
  const set = new Set();
  const sink = (genFile, genLine, genCol, kind) => {
    set.add([genFile, genLine, genCol, kind].join(""));
  };
  const jsFiles = walkFiles(distDir).filter((f) => /\.(?:m?js)$/.test(f));
  jsFiles.sort();
  const re = /\/\/[#@]\s*sourceMappingURL=(\S+)/g;
  for (const file of jsFiles) {
    const content = fs.readFileSync(file, "utf8");
    const genFile = relPosix(distDir, file);
    const fileDir = path.dirname(file);
    let m;
    while ((m = re.exec(content)) !== null) {
      const ref = m[1].trim();
      try {
        const dataMatch = DATA_MAP_RE.exec(ref);
        if (dataMatch) {
          const mapObj = JSON.parse(Buffer.from(dataMatch[1], "base64").toString("utf8"));
          processSourceMap(mapObj, fileDir, genFile, 0, 0, sink);
        } else if (!/^(?:https?:)?\/\//.test(ref)) {
          const mapPath = path.resolve(fileDir, ref);
          if (fs.existsSync(mapPath)) {
            const mapObj = JSON.parse(fs.readFileSync(mapPath, "utf8"));
            processSourceMap(mapObj, path.dirname(mapPath), genFile, 0, 0, sink);
          }
        }
      } catch {
        // malformed source map: ignore
      }
    }
  }
  return Array.from(set).map((key) => {
    const [gen_file, gen_line, gen_col, kind] = key.split("");
    return {
      gen_file,
      gen_line: Number(gen_line),
      gen_col: Number(gen_col),
      kind,
    };
  }).sort((a, b) => {
    const c1 = cmpStr(a.gen_file, b.gen_file);
    if (c1) return c1;
    if (a.gen_line !== b.gen_line) return a.gen_line - b.gen_line;
    if (a.gen_col !== b.gen_col) return a.gen_col - b.gen_col;
    return cmpStr(a.kind, b.kind);
  });
}

/* ---------- main audit ---------- */

const INTEGRITY_RE = /^(sha256|sha384|sha512)-[A-Za-z0-9+/]+={0,2}$/;

function viteAudit(distDir) {
  const mpath = path.join(distDir, "manifest.json");
  let manifest = {};
  if (fs.existsSync(mpath)) {
    try {
      manifest = JSON.parse(fs.readFileSync(mpath, "utf8"));
    } catch {
      manifest = {};
    }
  }

  // orphans
  const diskAssets = listAssets(distDir);
  const declared = new Set();
  for (const k of Object.keys(manifest)) {
    const ent = manifest[k];
    if (ent && typeof ent.file === "string") declared.add(ent.file);
    for (const c of ent?.css || []) declared.add(c);
  }
  const orphan_assets = diskAssets.filter((a) => !declared.has(a)).sort();

  // broken refs
  const brokenSet = new Set();
  const broken_refs = [];
  const addBroken = (entry, ref, reason) => {
    const key = [entry, ref, reason].join("");
    if (!brokenSet.has(key)) {
      brokenSet.add(key);
      broken_refs.push({ entry, ref, reason });
    }
  };
  for (const key of Object.keys(manifest).sort()) {
    const ent = manifest[key];
    if (!ent || typeof ent !== "object") continue;
    if (typeof ent.file === "string") {
      if (!fs.existsSync(path.join(distDir, ent.file))) {
        addBroken(key, ent.file, "missing_file");
      }
    }
    for (const c of ent.css || []) {
      if (!fs.existsSync(path.join(distDir, c))) addBroken(key, c, "missing_file");
    }
    for (const dk of ent.imports || []) {
      if (!Object.prototype.hasOwnProperty.call(manifest, dk)) {
        addBroken(key, dk, "missing_key");
      }
    }
    for (const dk of ent.dynamicImports || []) {
      if (!Object.prototype.hasOwnProperty.call(manifest, dk)) {
        addBroken(key, dk, "missing_key");
      }
    }
  }
  broken_refs.sort((a, b) =>
    cmpStr(a.entry, b.entry) || cmpStr(a.ref, b.ref) || cmpStr(a.reason, b.reason));

  // SRI
  const sri_failures = [];
  for (const key of Object.keys(manifest).sort()) {
    const ent = manifest[key];
    if (!ent || typeof ent !== "object") continue;
    const integrity = typeof ent.integrity === "string" ? ent.integrity : null;
    const fileAbs = typeof ent.file === "string" ? path.join(distDir, ent.file) : null;
    if (integrity !== null && INTEGRITY_RE.test(integrity) && fileAbs && fs.existsSync(fileAbs)) {
      const algo = integrity.slice(0, integrity.indexOf("-"));
      const actual = "sha" + algo.slice(3) + "-" +
        crypto.createHash(algo).update(fs.readFileSync(fileAbs)).digest("base64");
      if (actual !== integrity) sri_failures.push({ entry: key, file: ent.file, reason: "mismatch" });
    }
    if (ent.isEntry === true) {
      const ok = integrity !== null &&
        /^(sha384|sha512)-[A-Za-z0-9+/]+={0,2}$/.test(integrity);
      if (!ok) sri_failures.push({ entry: key, file: ent.file, reason: "weak_or_missing_sri" });
    }
  }
  sri_failures.sort((a, b) => cmpStr(a.entry, b.entry) || cmpStr(a.reason, b.reason));

  const import_cycles = findImportCycles(manifest);
  const secret_findings = findSecretFindings(distDir);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_failures,
    import_cycles,
    secret_findings,
  };
}

/* ============================================================
 * Part 5: benchmark
 * ========================================================== */

function runBench() {
  const t0 = performance.now();
  const rows = [];
  for (let i = 0; i < 4500; i++) {
    rows.push('<div id="item-' + i + '" class="row"><a href="/p/' + i + '" title="t">Go ' + i + "</a></div>");
  }
  const doc = "<section>" + rows.join("") + "</section>";
  let cleaned = 0;
  for (let r = 0; r < 2; r++) {
    const out = cleanHtml(doc);
    cleaned += out.html.length;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "domp-bench-"));
  const assetsDir = path.join(tmpDir, "assets");
  fs.mkdirSync(assetsDir);
  const manifest = {};
  const sampleBody = "export const v=1;\n";
  const sri = "sha384-" + crypto.createHash("sha384").update(sampleBody).digest("base64");
  for (let i = 0; i < 400; i++) {
    const rel = "assets/chunk_" + i + ".js";
    if (i < 60) fs.writeFileSync(path.join(tmpDir, rel), sampleBody);
    manifest["src/m_" + i + ".ts"] = {
      file: rel,
      isEntry: i < 20,
      imports: i < 4 ? ["src/m_" + ((i + 1) % 4) + ".ts"] : [],
      integrity: i < 60 ? sri : undefined,
    };
  }
  fs.writeFileSync(path.join(assetsDir, "orphan.js"), "console.log(0);\n");
  fs.writeFileSync(path.join(tmpDir, "manifest.json"), JSON.stringify(manifest));
  let audit = null;
  for (let r = 0; r < 4; r++) audit = viteAudit(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    cleaned_bytes: cleaned,
    orphans: audit.orphan_assets.length,
    cycles: audit.import_cycles.length,
    broken: audit.broken_refs.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

const [, , cmd, ...rest] = process.argv;
if (cmd === "clean" && rest[0]) {
  console.log(JSON.stringify(cleanHtml(fs.readFileSync(rest[0], "utf8"))));
} else if (cmd === "viteaudit" && rest[0]) {
  console.log(JSON.stringify(viteAudit(rest[0])));
} else if (cmd === "bench") {
  console.log(JSON.stringify(runBench()));
} else {
  console.error("usage: dompurix.mjs <clean|viteaudit|bench> [arg]");
  process.exit(2);
}
