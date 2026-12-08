#!/usr/bin/env node
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const NBSP = String.fromCharCode(0xa0);
const SOFT_HYPHEN = String.fromCharCode(0xad);
const REPLACEMENT = String.fromCharCode(0xfffd);

const RESERVED_GLOBAL_NAMES = new Set([
  "location", "document", "window", "top", "parent", "self", "cookie",
  "domain", "body", "head", "scripts", "forms", "anchors", "images",
  "embeds", "links", "defaultview", "currentscript", "implementation",
  "url", "baseuri", "createelement", "getelementbyid", "constructor",
  "__proto__", "prototype", "tostring", "valueof",
]);

const FORM_NATIVE_NAMES = new Set([
  "action", "submit", "reset", "method", "elements", "attributes",
  "nodename", "parentnode", "length",
]);

const SAFE_TAGS = new Set([
  "div", "section", "article", "p", "span", "br", "hr", "b", "strong",
  "i", "em", "u", "ul", "ol", "li", "a", "img", "form", "label", "input",
  "select", "option", "button", "code", "pre", "table", "thead", "tbody",
  "tr", "th", "td", "h1", "h2", "h3", "h4", "h5", "h6",
]);

const DANGEROUS_CONTAINERS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math", "noscript",
  "template", "textarea", "title", "xmp", "listing", "plaintext",
]);

const VOID_TAGS = new Set(["br", "hr", "img", "input"]);

const URL_ATTR_FOR_TAG = Object.freeze({ a: "href", img: "src", form: "action" });

const EXTRA_ATTRS = Object.freeze({
  a: new Set(["href", "title"]),
  img: new Set(["src", "alt"]),
  label: new Set(["for"]),
  input: new Set(["type", "value", "placeholder"]),
  button: new Set(["type"]),
  option: new Set(["value"]),
  form: new Set(["method", "action"]),
});

const GLOBAL_ATTRS = new Set(["id", "name", "class"]);

const DANGEROUS_ATTRS = new Set([
  "style", "srcdoc", "formaction", "xlink:href", "ping", "autofocus",
  "background",
]);

const INPUT_TYPES = new Set([
  "text", "email", "number", "checkbox", "radio", "search", "url", "tel",
  "date", "submit",
]);

const NAMED_ENTITIES = Object.freeze({
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: NBSP,
  colon: ":", sol: "/", bsol: "\\", num: "#", quest: "?", equals: "=",
  percnt: "%", plus: "+", comma: ",", period: ".", semi: ";", lowbar: "_",
  grave: "`", lpar: "(", rpar: ")", ast: "*", commat: "@", tab: "\t",
  newline: "\n", excl: "!", dollar: "$", shy: SOFT_HYPHEN,
});

const NAMED_ENTITY_RE = new RegExp(
  "&(" + Object.keys(NAMED_ENTITIES).join("|") + ");?",
  "gi"
);

function decodeNumericEntities(s) {
  return s
    .replace(/&#x([0-9a-fA-F]+);?/g, (m, hex) => {
      const code = parseInt(hex, 16);
      return code >= 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : REPLACEMENT;
    })
    .replace(/&#([0-9]+);?/g, (m, dec) => {
      const code = parseInt(dec, 10);
      return code >= 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : REPLACEMENT;
    });
}

function decodeNamedEntities(s) {
  return s.replace(NAMED_ENTITY_RE, (m, name) => NAMED_ENTITIES[name.toLowerCase()]);
}

// Repeated decoding defeats nested encodings such as `&amp;#106;avascript:`.
function decodeEntities(value) {
  let cur = String(value);
  for (let round = 0; round < 6; round++) {
    const next = decodeNamedEntities(decodeNumericEntities(cur));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const URL_NOISE_RE = new RegExp(
  "[" + String.fromCharCode(0) + "-" + String.fromCharCode(0x20) +
  String.fromCharCode(0x7f) + "]",
  "g"
);

function stripUrlNoise(value) {
  return value.replace(URL_NOISE_RE, "");
}

function isSafeUrl(value) {
  const normalized = stripUrlNoise(decodeEntities(value)).toLowerCase();
  if (normalized.startsWith("https:")) return true;
  if (normalized.startsWith("http:")) return true;
  if (normalized.startsWith("mailto:")) return true;
  if (normalized.startsWith("//")) return false;
  return normalized.startsWith("/");
}

const SAFE_IDENT_RE = /^[a-z][a-z0-9_-]{0,48}$/i;

function decodedIdentifier(value) {
  const v = decodeEntities(value);
  if (!SAFE_IDENT_RE.test(v)) return null;
  if (RESERVED_GLOBAL_NAMES.has(v.toLowerCase())) return null;
  return v;
}

const SAFE_CLASS_RE = /^[a-zA-Z0-9_ -]+$/;

function hasDangerousAttributeName(name) {
  const lower = name.toLowerCase();
  if (DANGEROUS_ATTRS.has(lower)) return true;
  if (lower.length > 2 && lower.startsWith("on")) return true;
  return false;
}

function escapeAttrValue(value) {
  return value.replace(/"/g, "&quot;");
}

const isWs = (c) => c === " " || c === "\t" || c === "\n" || c === "\r" || c === "\f";

function parseStartTag(raw, lt) {
  const n = raw.length;
  let i = lt + 1;
  const nameStart = i;
  while (i < n) {
    const c = raw[i];
    if (isWs(c) || c === "/" || c === ">" || c === "<") break;
    i++;
  }
  const name = raw.slice(nameStart, i).toLowerCase();
  const attrs = [];
  let selfClosing = false;
  while (i < n) {
    while (i < n && isWs(raw[i])) i++;
    if (i >= n) break;
    if (raw[i] === ">") {
      i++;
      break;
    }
    if (raw[i] === "/" && raw[i + 1] === ">") {
      i += 2;
      selfClosing = true;
      break;
    }
    const attrStart = i;
    while (i < n) {
      const c = raw[i];
      if (isWs(c) || c === "=" || c === ">" || c === "/" || c === "<") break;
      i++;
    }
    if (attrStart === i) {
      i++;
      continue;
    }
    const attrName = raw.slice(attrStart, i);
    while (i < n && isWs(raw[i])) i++;
    let value = "";
    let hasValue = false;
    if (raw[i] === "=") {
      hasValue = true;
      i++;
      while (i < n && isWs(raw[i])) i++;
      if (raw[i] === '"' || raw[i] === "'") {
        const quote = raw[i];
        i++;
        const start = i;
        while (i < n && raw[i] !== quote) i++;
        value = raw.slice(start, i);
        if (i < n) i++;
      } else {
        const start = i;
        while (i < n && !isWs(raw[i]) && raw[i] !== ">") i++;
        value = raw.slice(start, i);
      }
    }
    attrs.push({ name: attrName, value, hasValue });
  }
  return { name, attrs, end: i, selfClosing };
}

function findClosingTag(raw, tagName, from) {
  const escaped = tagName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp("<\\/\\s*" + escaped + "\\s*>", "gi");
  re.lastIndex = from;
  const m = re.exec(raw);
  return m ? m.index + m[0].length : raw.length;
}

function serializeOpenTag(name, attrs) {
  let out = "<" + name;
  for (const a of attrs) {
    out += " " + a.name;
    if (a.hasValue) out += '="' + escapeAttrValue(a.value) + '"';
  }
  return out + ">";
}

// ---------------------------------------------------------------------------
// HTML sanitizer
// ---------------------------------------------------------------------------
function sanitizeAttributes(tag, rawAttrs, state) {
  const kept = [];
  const seen = new Set();
  const urlAttr = URL_ATTR_FOR_TAG[tag] || null;
  const extra = EXTRA_ATTRS[tag];

  // Gather first; duplicate handling needs every value for a given name.
  const byName = new Map();
  for (const a of rawAttrs) {
    const lower = a.name.toLowerCase();
    if (!byName.has(lower)) byName.set(lower, []);
    byName.get(lower).push(a);
  }

  for (const [name, list] of byName) {
    if (seen.has(name)) continue;
    seen.add(name);

    if (name === "id" || name === "name" || (name === "for" && tag === "label")) {
      // Duplicate declarations of the same attribute name are collapsed onto
      // the first occurrence; later ones are dropped and counted so a parser
      // that honors the last value cannot keep a reserved identifier.
      let keptOne = false;
      for (const a of list) {
        if (keptOne) {
          state.clobber++;
          continue;
        }
        const ident = decodedIdentifier(a.value);
        if (ident === null) {
          state.clobber++;
          continue;
        }
        if (name === "name" && state.inForm && FORM_NATIVE_NAMES.has(ident.toLowerCase())) {
          state.clobber++;
          continue;
        }
        if (name === "id") {
          if (state.seenIds.has(ident)) {
            state.clobber++;
            continue;
          }
          state.seenIds.add(ident);
        }
        kept.push({ name, value: ident, hasValue: true });
        keptOne = true;
      }
      continue;
    }

    if (name === "class") {
      const val = list[0].value;
      if (SAFE_CLASS_RE.test(val)) kept.push({ name, value: val, hasValue: true });
      continue;
    }

    if (hasDangerousAttributeName(name)) {
      state.xss += list.length;
      continue;
    }

    if (urlAttr && name === urlAttr) {
      let safe = true;
      for (const a of list) if (!isSafeUrl(a.value)) safe = false;
      if (!safe) {
        state.xss++;
        continue;
      }
      kept.push({ name, value: decodeEntities(list[0].value), hasValue: true });
      continue;
    }

    if (extra && extra.has(name)) {
      if (tag === "input" && name === "type") {
        const val = list[0].value.toLowerCase();
        if (!INPUT_TYPES.has(val)) {
          state.xss++;
          continue;
        }
        kept.push({ name, value: val, hasValue: true });
        continue;
      }
      if (tag === "form" && name === "method") {
        const val = list[0].value.toLowerCase();
        if (val !== "get" && val !== "post") {
          state.xss++;
          continue;
        }
        kept.push({ name, value: val, hasValue: true });
        continue;
      }
      if (tag === "button" && name === "type") {
        const val = list[0].value.toLowerCase();
        if (val !== "button" && val !== "submit") {
          state.xss++;
          continue;
        }
        kept.push({ name, value: val, hasValue: true });
        continue;
      }
      kept.push({ name, value: list[0].value, hasValue: list[0].hasValue });
      continue;
    }

    // Anything outside the whitelist is dropped silently (not counted).
  }
  return kept;
}

function cleanHtml(raw) {
  const state = { clobber: 0, xss: 0, inForm: 0, seenIds: new Set() };
  const out = [];
  const stack = [];
  let i = 0;
  const n = raw.length;

  const emitText = (text) => {
    if (text) out.push(text.replace(/</g, "&lt;"));
  };

  const closeTo = (index) => {
    while (stack.length > index) {
      const name = stack.pop();
      if (name === "form" && state.inForm > 0) state.inForm--;
      out.push("</" + name + ">");
    }
  };

  while (i < n) {
    if (raw[i] !== "<") {
      let next = raw.indexOf("<", i);
      if (next === -1) next = n;
      emitText(raw.slice(i, next));
      i = next;
      continue;
    }

    if (raw.startsWith("<!--", i)) {
      const close = raw.indexOf("-->", i + 4);
      i = close === -1 ? n : close + 3;
      state.xss++;
      continue;
    }

    if (raw.startsWith("<?", i)) {
      const close = raw.indexOf(">", i + 2);
      i = close === -1 ? n : close + 1;
      state.xss++;
      continue;
    }

    if (raw.startsWith("<!", i)) {
      const close = raw.indexOf(">", i + 2);
      i = close === -1 ? n : close + 1;
      continue;
    }

    if (raw[i + 1] === "/") {
      const close = raw.indexOf(">", i + 2);
      if (close === -1) {
        emitText(raw.slice(i));
        i = n;
        continue;
      }
      const name = raw.slice(i + 2, close).trim().toLowerCase();
      const idx = stack.lastIndexOf(name);
      if (idx !== -1) closeTo(idx);
      i = close + 1;
      continue;
    }

    const parsed = parseStartTag(raw, i);
    const tag = parsed.name;
    i = parsed.end;

    if (!tag) {
      emitText("<");
      continue;
    }

    if (DANGEROUS_CONTAINERS.has(tag)) {
      state.xss++;
      // `plaintext` has no closing tag and swallows the rest of the document;
      // every other raw container ends at its own (possibly mutated) close.
      i = tag === "plaintext" ? n : findClosingTag(raw, tag, i);
      continue;
    }

    if (!SAFE_TAGS.has(tag)) {
      // Unknown / non-whitelisted elements are dropped; content keeps scanning.
      state.xss++;
      continue;
    }

    const attrs = sanitizeAttributes(tag, parsed.attrs, state);
    if (tag === "form") state.inForm++;
    out.push(serializeOpenTag(tag, attrs));

    if (VOID_TAGS.has(tag)) continue;

    if (parsed.selfClosing) {
      out.push("</" + tag + ">");
      if (tag === "form" && state.inForm > 0) state.inForm--;
      continue;
    }

    stack.push(tag);
  }

  return {
    ok: true,
    html: out.join(""),
    blocked_clobber: state.clobber,
    blocked_xss: state.xss,
  };
}

function listAssets(dir, base, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) listAssets(full, base, out);
    else if (/\.(?:m?js|css)$/.test(ent.name)) out.push(path.relative(base, full).replace(/\\/g, "/"));
  }
  return out;
}

function listScriptFiles(dir, base, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) listScriptFiles(full, base, out);
    else if (/\.(?:m?js)$/.test(ent.name)) out.push(path.relative(base, full).replace(/\\/g, "/"));
  }
  return out;
}

const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=]+)$/;

const HASH_ALGO_FOR = { sha256: "sha256", sha384: "sha384", sha512: "sha512" };
const STRONG_ALGOS = new Set(["sha384", "sha512"]);

function fileDigest(filePath, cache, algo) {
  const key = algo + "\0" + filePath;
  if (cache.has(key)) return cache.get(key);
  const digest = crypto.createHash(algo).update(fs.readFileSync(filePath)).digest("base64");
  cache.set(key, digest);
  return digest;
}

// Collect one mapping entry per generated segment from a plain v3 map whose
// mappings are relative to `offsetLine` / `offsetCol`.
function collectMappings(map, offsetLine, offsetCol, out) {
  if (!map || typeof map !== "object" || Array.isArray(map.sections)) return out;
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const mappings = typeof map.mappings === "string" ? map.mappings : "";
  let genLine = 0;
  let genCol = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let pos = 0;
  const len = mappings.length;

  while (pos < len) {
    const ch = mappings.charCodeAt(pos);
    if (ch === 59) { // ';'
      genLine++;
      genCol = 0;
      pos++;
      continue;
    }
    if (ch === 44) { // ','
      pos++;
      continue;
    }
    const segStart = pos;
    while (pos < len && mappings.charCodeAt(pos) !== 44 && mappings.charCodeAt(pos) !== 59) pos++;
    const vals = decodeVlq(mappings, segStart, pos);
    if (vals.length === 0) continue;
    genCol += vals[0];
    let source = null;
    let oLine = null;
    let oCol = null;
    if (vals.length >= 4) {
      srcIdx += vals[1];
      origLine += vals[2];
      origCol += vals[3];
      source = sources[srcIdx] === undefined ? null : sources[srcIdx];
      oLine = origLine;
      oCol = origCol;
    }
    out.push({
      genLine: offsetLine + genLine,
      genCol: (genLine ? 0 : offsetCol) + genCol,
      source,
      origLine: oLine,
      origCol: oCol,
    });
  }
  return out;
}

const B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_LOOKUP = new Int16Array(128).fill(-1);
for (let i = 0; i < B64_ALPHABET.length; i++) {
  B64_LOOKUP[B64_ALPHABET.charCodeAt(i)] = i;
}

function decodeVlq(text, start, end) {
  const values = [];
  let i = start;
  while (i < end) {
    let value = 0;
    let shift = 0;
    let digit;
    do {
      const code = text.charCodeAt(i);
      digit = code < 128 ? B64_LOOKUP[code] : -1;
      if (digit < 0) return values; // stop on malformed input
      i++;
      value += (digit & 31) * Math.pow(2, shift);
      shift += 5;
    } while ((digit & 32) !== 0 && i < end);
    const negative = value & 1;
    value = Math.floor(value / 2);
    values.push(negative ? -value : value);
  }
  return values;
}

function sourceMapUnits(map, offsetLine = 0, offsetCol = 0, out = []) {
  if (!map || typeof map !== "object") return out;
  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      if (!section || typeof section !== "object") continue;
      const off = section.offset || { line: 0, column: 0 };
      const line = offsetLine + (off.line || 0);
      const col = (off.line ? 0 : offsetCol) + (off.column || 0);
      sourceMapUnits(section.map, line, col, out);
    }
    return out;
  }
  out.push({ map, offsetLine, offsetCol });
  return out;
}

function indexToLineCol(text, index) {
  let line = 0;
  let last = 0;
  for (let i = 0; i < index; i++) {
    if (text.charCodeAt(i) === 10) {
      line++;
      last = i + 1;
    }
  }
  return [line, index - last];
}

// Convert an original-source position back to the generated position using
// the mapped segment that encloses it on the same line.
function reverseMap(mapsBySource, source, origLine, origCol) {
  const entries = mapsBySource.get(source);
  if (!entries || entries.length === 0) return null;
  let best = null;
  for (const e of entries) {
    if (e.origLine !== origLine || e.origCol === null) continue;
    if (e.origCol > origCol) continue;
    if (best === null || e.origCol > best.origCol) best = e;
  }
  if (best === null) return null;
  return { genLine: best.genLine, genCol: best.genCol + (origCol - best.origCol) };
}

function collectSecretFindings(distDir) {
  const findings = [];
  const seen = new Set();
  const scripts = listScriptFiles(distDir, distDir).sort();

  for (const rel of scripts) {
    const full = path.join(distDir, rel);
    let body;
    try {
      body = fs.readFileSync(full, "utf8");
    } catch {
      continue;
    }

    const maps = [];
    let mapMatch;
    SOURCE_MAP_COMMENT_RE.lastIndex = 0;
    while ((mapMatch = SOURCE_MAP_COMMENT_RE.exec(body)) !== null) {
      const url = mapMatch[1];
      const inline = extractInlineMap(url);
      if (inline) {
        maps.push(inline);
        continue;
      }
      if (/^(?:https?:)?\/\//.test(url) || url.startsWith("data:")) continue;
      const resolved = path.resolve(path.dirname(full), url);
      if (fs.existsSync(resolved)) {
        try {
          maps.push(JSON.parse(fs.readFileSync(resolved, "utf8")));
        } catch {
          /* malformed map is ignored for secret scanning */
        }
      }
    }

    const pushFinding = (genLine, genCol, kind) => {
      const key = rel + "\0" + genLine + "\0" + genCol + "\0" + kind;
      if (seen.has(key)) return;
      seen.add(key);
      findings.push({ gen_file: rel, gen_line: genLine, gen_col: genCol, kind });
    };

    for (const map of maps) {
      for (const unit of sourceMapUnits(map)) {
        const entries = [];
        collectMappings(unit.map, unit.offsetLine, unit.offsetCol, entries);
        const bySource = new Map();
        for (const e of entries) {
          if (e.source === null) continue;
          if (!bySource.has(e.source)) bySource.set(e.source, []);
          bySource.get(e.source).push(e);
        }

        const sources = Array.isArray(unit.map.sources) ? unit.map.sources : [];
        const contents = Array.isArray(unit.map.sourcesContent) ? unit.map.sourcesContent : [];
        for (let s = 0; s < contents.length; s++) {
          const content = contents[s];
          if (typeof content !== "string") continue;
          const sourceName = sources[s] === undefined ? null : sources[s];
          if (sourceName === null) continue;
          scanSecretsInText(content, (kind, index) => {
            const [oLine, oCol] = indexToLineCol(content, index);
            const gen = reverseMap(bySource, sourceName, oLine, oCol);
            if (gen === null) return;
            pushFinding(gen.genLine + 1, gen.genCol + 1, kind);
          });
        }
      }
    }

    // Secrets are harvested from the source maps (external, inline and Index
    // Map sections) only, keyed back to generated positions via the VLQ data.
  }

  findings.sort((a, b) =>
    a.gen_file < b.gen_file ? -1 : a.gen_file > b.gen_file ? 1 :
    a.gen_line - b.gen_line ||
    a.gen_col - b.gen_col ||
    (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0)
  );
  return findings;
}

const SOURCE_MAP_COMMENT_RE = /(?:\/\/|\/\*)#\s*sourceMappingURL=([^\s*]+)\s*(?:\*\/)?/g;

function extractInlineMap(url) {
  const prefix = "data:application/json;base64,";
  const prefixPlain = "data:application/json,";
  if (url.startsWith(prefix)) {
    const payload = url.slice(prefix.length);
    try {
      return JSON.parse(Buffer.from(payload, "base64").toString("utf8"));
    } catch {
      return null;
    }
  }
  if (url.startsWith(prefixPlain)) {
    try {
      return JSON.parse(decodeURIComponent(url.slice(prefixPlain.length)));
    } catch {
      return null;
    }
  }
  return null;
}

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /\bAKIA[0-9A-Z]{16}\b/g },
  { kind: "github_token", re: /\bgh[pousr]_[A-Za-z0-9]{36,}\b/g },
  { kind: "private_key", re: /-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----/g },
  { kind: "bearer_secret", re: /\bBearer\s+[A-Za-z0-9._~+/=-]{16,}/g },
];

function scanSecretsInText(text, callback) {
  for (const pattern of SECRET_PATTERNS) {
    pattern.re.lastIndex = 0;
    let m;
    while ((m = pattern.re.exec(text)) !== null) {
      callback(pattern.kind, m.index);
      if (m.index === pattern.re.lastIndex) pattern.re.lastIndex++;
    }
  }
}


function findImportCycles(manifest) {
  const keys = Object.keys(manifest).sort();
  const indexOf = new Map(keys.map((k, i) => [k, i]));
  const adj = new Map();
  for (const k of keys) {
    const ent = manifest[k] || {};
    const deps = [];
    const seenDep = new Set();
    for (const dep of ent.imports || []) {
      if (typeof dep !== "string" || !indexOf.has(dep) || seenDep.has(dep)) continue;
      seenDep.add(dep);
      deps.push(dep);
    }
    adj.set(k, deps);
  }

  const cycles = new Set();
  const path = [];
  const onPath = new Set();

  const dfs = (start, node) => {
    const neighbors = adj.get(node) || [];
    for (const next of neighbors) {
      const nextIdx = indexOf.get(next);
      if (nextIdx === undefined || nextIdx < indexOf.get(start)) continue;
      if (next === start) {
        // Canonical form: rotate so the lexicographically smallest key leads,
        // then close the ring with that key again.
        let minIdx = 0;
        for (let i = 1; i < path.length; i++) if (path[i] < path[minIdx]) minIdx = i;
        const rotated = path.slice(minIdx).concat(path.slice(0, minIdx));
        rotated.push(rotated[0]);
        cycles.add(JSON.stringify(rotated));
        continue;
      }
      if (onPath.has(next)) continue;
      onPath.add(next);
      path.push(next);
      dfs(start, next);
      path.pop();
      onPath.delete(next);
    }
  };

  for (const start of keys) {
    path.length = 0;
    onPath.clear();
    path.push(start);
    onPath.add(start);
    dfs(start, start);
  }

  const result = [];
  for (const glyph of cycles) result.push(JSON.parse(glyph));
  result.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i++) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return a.length - b.length;
  });
  return result;
}

function viteAudit(distDir) {
  const mpath = path.join(distDir, "manifest.json");
  let manifest = {};
  if (fs.existsSync(mpath)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(mpath, "utf8"));
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) manifest = parsed;
    } catch {
      manifest = {};
    }
  }

  const diskAssets = listAssets(path.join(distDir, "assets"), distDir);
  const declared = new Set();
  for (const k of Object.keys(manifest)) {
    const ent = manifest[k] || {};
    if (typeof ent.file === "string") declared.add(ent.file);
    if (Array.isArray(ent.css)) {
      for (const c of ent.css) if (typeof c === "string") declared.add(c);
    }
  }

  const orphan_assets = diskAssets.filter((a) => !declared.has(a)).sort();

  const broken = new Map();
  const sri = new Map();
  const digestCache = new Map();
  const existsCache = new Map();
  const fileExists = (rel) => {
    if (existsCache.has(rel)) return existsCache.get(rel);
    const ok = fs.existsSync(path.join(distDir, rel));
    existsCache.set(rel, ok);
    return ok;
  };

  for (const key of Object.keys(manifest).sort()) {
    const ent = manifest[key] || {};

    const pathRefs = [];
    if (typeof ent.file === "string") pathRefs.push(ent.file);
    if (Array.isArray(ent.css)) {
      for (const c of ent.css) if (typeof c === "string") pathRefs.push(c);
    }
    for (const ref of pathRefs) {
      if (!fileExists(ref)) {
        broken.set(JSON.stringify([key, ref, "missing_file"]), { entry: key, ref, reason: "missing_file" });
      }
    }

    for (const field of ["imports", "dynamicImports"]) {
      const deps = ent[field];
      if (!Array.isArray(deps)) continue;
      for (const dep of deps) {
        if (typeof dep !== "string") continue;
        if (!Object.prototype.hasOwnProperty.call(manifest, dep)) {
          broken.set(JSON.stringify([key, dep, "missing_key"]), { entry: key, ref: dep, reason: "missing_key" });
        }
      }
    }

    const hasFile = typeof ent.file === "string" && fileExists(ent.file);
    const integrityTokens = typeof ent.integrity === "string" ? ent.integrity.trim().split(/\s+/).filter(Boolean) : [];
    const validTokens = integrityTokens.filter((t) => SRI_RE.test(t));

    if (integrityTokens.length > 0 && hasFile) {
      if (validTokens.length === 0) {
        sri.set(JSON.stringify([key, "mismatch"]), { entry: key, file: ent.file, reason: "mismatch" });
      } else {
        let matched = false;
        for (const token of validTokens) {
          const m = SRI_RE.exec(token);
          const actual = fileDigest(path.join(distDir, ent.file), digestCache, HASH_ALGO_FOR[m[1]]);
          if (actual === m[2]) {
            matched = true;
            break;
          }
        }
        if (!matched) {
          sri.set(JSON.stringify([key, "mismatch"]), { entry: key, file: ent.file, reason: "mismatch" });
        }
      }
    }

    if (ent.isEntry === true) {
      const strong = validTokens.some((t) => STRONG_ALGOS.has(SRI_RE.exec(t)[1]));
      if (!strong) {
        sri.set(JSON.stringify([key, "weak_or_missing_sri"]), {
          entry: key,
          file: ent.file === undefined ? null : ent.file,
          reason: "weak_or_missing_sri",
        });
      }
    }
  }

  const broken_refs = [...broken.values()].sort((a, b) => {
    if (a.entry !== b.entry) return a.entry < b.entry ? -1 : 1;
    if (a.ref !== b.ref) return a.ref < b.ref ? -1 : 1;
    if (a.reason !== b.reason) return a.reason < b.reason ? -1 : 1;
    return 0;
  });

  const sri_failures = [...sri.values()].sort((a, b) => {
    if (a.entry !== b.entry) return a.entry < b.entry ? -1 : 1;
    if (a.reason !== b.reason) return a.reason < b.reason ? -1 : 1;
    return 0;
  });

  const import_cycles = findImportCycles(manifest);
  const secret_findings = collectSecretFindings(distDir);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_failures,
    import_cycles,
    secret_findings,
  };
}

function encodeVlqSegment(values) {
  return values.map((v) => {
    let n = v < 0 ? (-v * 2) + 1 : v * 2;
    let out = "";
    do {
      let digit = n & 31;
      n = Math.floor(n / 32);
      if (n > 0) digit |= 32;
      out += B64_ALPHABET[digit];
    } while (n > 0);
    return out;
  }).join("");
}

function buildLineMappings(lineCount) {
  // Map each generated line to the same original line (delta +1 after the
  // first), which is how identity-ish maps from real compilers behave.
  const parts = [];
  for (let i = 0; i < lineCount; i++) {
    parts.push(encodeVlqSegment([0, 0, i === 0 ? 0 : 1, 0]));
  }
  return parts.join(";");
}

function buildBenchInlineMap(sourceName, content) {
  const lines = content.split("\n");
  const map = {
    version: 3,
    sources: [sourceName],
    sourcesContent: [content],
    names: [],
    mappings: buildLineMappings(lines.length),
  };
  return "data:application/json;base64," + Buffer.from(JSON.stringify(map)).toString("base64");
}

function runBench() {
  const t0 = performance.now();
  const rows = [];
  for (let i = 0; i < 4500; i++) {
    rows.push(`<div id="item-${i}" class="row"><a href="/p/${i}" title="t">Go ${i}</a></div>`);
  }
  const doc = `<section>${rows.join("")}</section>`;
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
    const rel = `assets/chunk_${i}.js`;
    if (i < 60) fs.writeFileSync(path.join(tmpDir, rel), sampleBody);
    manifest[`src/m_${i}.ts`] = {
      file: rel,
      isEntry: i < 20,
      imports: i < 4 ? [`src/m_${(i + 1) % 4}.ts`] : [],
      integrity: i < 60 ? sri : undefined,
    };
  }
  fs.writeFileSync(path.join(assetsDir, "orphan.js"), "console.log(0);\n");

  const secretSource = "const key = 'AKIA1234567890ABCDEF';\nconst token = 'ghp_abcdefghijklmnopqrstuvwxyz0123456789';\n";
  const mapUrl = buildBenchInlineMap("src/secret.ts", secretSource);
  fs.writeFileSync(
    path.join(assetsDir, "inline.js"),
    "export const q=2;\n//# sourceMappingURL=" + mapUrl + "\n"
  );
  const externalSource = "export const s=3;\nconst aws='AKIAZZZZZZZZZZZZZZZZ';\n";
  fs.writeFileSync(path.join(assetsDir, "external.js"), "export const s=3;\n//# sourceMappingURL=external.js.map\n");
  const externalMap = {
    version: 3,
    sources: ["src/external.ts"],
    sourcesContent: [externalSource],
    names: [],
    mappings: buildLineMappings(3),
  };
  fs.writeFileSync(path.join(assetsDir, "external.js.map"), JSON.stringify(externalMap));

  fs.writeFileSync(path.join(tmpDir, "manifest.json"), JSON.stringify(manifest));
  let audit = null;
  for (let r = 0; r < 3; r++) audit = viteAudit(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    cleaned_bytes: cleaned,
    orphans: audit.orphan_assets.length,
    cycles: audit.import_cycles.length,
    broken: audit.broken_refs.length,
    secrets: audit.secret_findings.length,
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
} else if (cmd) {
  console.error("usage: dompurix.mjs <clean|viteaudit|bench> [arg]");
  process.exit(2);
}

export { cleanHtml, viteAudit, findImportCycles, collectSecretFindings };
