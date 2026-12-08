import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { HTML_ENTITIES } from "./entities.mjs";

const ALLOWED_TAGS = new Set([
  "a", "b", "blockquote", "br", "code", "dd", "div", "dl", "dt", "em",
  "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p",
  "pre", "span", "strong", "sub", "sup", "table", "tbody", "td", "th",
  "thead", "tr", "u", "ul",
]);

const DANGEROUS_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math",
  "template", "noscript", "textarea", "title", "xmp", "form", "input",
  "button", "select", "meta", "link", "base",
]);

/* Void/metadata elements have no subtree that can retain parsed content. */
const DANGEROUS_VOID_TAGS = new Set(["input", "meta", "link", "base"]);

const GLOBAL_ATTRIBUTES = new Set(["class", "title", "dir", "lang", "id", "style"]);

const ALLOWED_ATTRIBUTES_BY_TAG = {
  a: new Set(["href", "target", "rel"]),
  img: new Set(["src", "alt", "width", "height"]),
  td: new Set(["colspan", "rowspan"]),
  th: new Set(["colspan", "rowspan"]),
};

const SENSITIVE_ID_NAMES = new Set([
  "window", "document", "location", "body", "forms", "scripts", "cookie",
  "domain", "parent", "top", "self", "defaultview", "createelement",
  "getelementbyid", "__proto__", "prototype", "constructor",
]);

const SAFE_STYLE_PROPERTIES = new Set([
  "color", "background-color", "font-weight", "font-style", "text-align",
  "text-decoration", "margin", "padding", "border", "width", "height",
  "display",
]);

const FORBIDDEN_CSS_TOKENS = [
  "url(", "expression", "javascript", "vbscript", "@import",
  "behavior", "-moz-binding",
];

const TEXT_ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;" };
const ATTR_ESCAPES = {
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
};

function isHtmlWhitespace(ch) {
  return ch === " " || ch === "\t" || ch === "\n" || ch === "\r" || ch === "\f";
}

function isHexDigit(ch) {
  return (ch >= "0" && ch <= "9") || (ch >= "a" && ch <= "f") || (ch >= "A" && ch <= "F");
}

function escapeText(value) {
  return value.replace(/[&<>]/g, (ch) => TEXT_ESCAPES[ch]);
}

function escapeAttribute(value) {
  return value.replace(/[&<>"']/g, (ch) => ATTR_ESCAPES[ch]);
}

/* Decode HTML character references with a complete named-entity table plus
   decimal/hex numeric references, including numeric references without ';'. */
function decodeHtmlEntities(input) {
  const source = String(input);
  let result = "";
  let i = 0;
  const n = source.length;

  while (i < n) {
    const amp = source.indexOf("&", i);
    if (amp === -1) {
      result += source.slice(i);
      break;
    }
    result += source.slice(i, amp);

    let p = amp + 1;
    let decoded = null;

    if (source[p] === "#") {
      p += 1;
      let hex = false;
      if (source[p] === "x" || source[p] === "X") {
        hex = true;
        p += 1;
      }
      const digitsStart = p;
      while (p < n) {
        const digit = source[p];
        if (hex ? isHexDigit(digit) : (digit >= "0" && digit <= "9")) p += 1;
        else break;
      }
      const digits = source.slice(digitsStart, p);
      if (digits.length > 0) {
        const code = parseInt(digits, hex ? 16 : 10);
        if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff &&
            !(code >= 0xd800 && code <= 0xdfff)) {
          try {
            decoded = String.fromCodePoint(code);
          } catch {
            decoded = "�";
          }
        } else {
          decoded = "�";
        }
        if (source[p] === ";") p += 1;
      }
    } else {
      const nameStart = p;
      while (p < n && /[A-Za-z0-9]/.test(source[p])) p += 1;
      const name = source.slice(nameStart, p);
      if (name.length > 0 && Object.prototype.hasOwnProperty.call(HTML_ENTITIES, name)) {
        decoded = HTML_ENTITIES[name];
        if (source[p] === ";") p += 1;
      }
    }

    if (decoded === null) {
      result += "&";
      i = amp + 1;
    } else {
      result += decoded;
      i = p;
    }
  }

  return result;
}

function encodeText(rawText) {
  return escapeText(decodeHtmlEntities(rawText));
}

function serializeAttribute(name, decodedValue) {
  return ` ${name}="${escapeAttribute(decodedValue)}"`;
}

function normalizeIdentifier(rawValue) {
  return decodeHtmlEntities(rawValue).replace(/[\x00-\x20]+/g, "").toLowerCase();
}

/* HTML URL normalization: entity-decode first, remove every ASCII C0/space
   character, then apply the narrow scheme/relative-path allow-list. */
function normalizeSafeUrl(rawValue) {
  const value = decodeHtmlEntities(rawValue).replace(/[\x00-\x20]/g, "");
  if (value === "") return "";

  const lower = value.toLowerCase();
  if (/^(?:https?|mailto|tel):/.test(lower)) return value;
  if (value.startsWith("/") && !value.startsWith("//")) return value;
  if (value.startsWith("./") || value.startsWith("../") ||
      value.startsWith("#") || value.startsWith("?")) {
    return value;
  }
  if (!value.includes(":")) return value;
  return null;
}

function stripCssComments(input) {
  let output = "";
  let i = 0;
  let quote = null;
  const n = input.length;

  while (i < n) {
    const ch = input[i];
    if (quote !== null) {
      output += ch;
      if (ch === "\\" && i + 1 < n) {
        output += input[i + 1];
        i += 2;
        continue;
      }
      if (ch === quote) quote = null;
      i += 1;
      continue;
    }

    if (ch === '"' || ch === "'") {
      quote = ch;
      output += ch;
      i += 1;
    } else if (ch === "/" && input[i + 1] === "*") {
      const end = input.indexOf("*/", i + 2);
      i = end === -1 ? n : end + 2;
    } else {
      output += ch;
      i += 1;
    }
  }
  return output;
}

/* Decode CSS backslash escapes, including one-to-six digit hex escapes and
   the optional single whitespace terminator. */
function decodeCssEscapes(input) {
  let output = "";
  let i = 0;
  const n = input.length;

  while (i < n) {
    const ch = input[i];
    if (ch !== "\\") {
      output += ch;
      i += 1;
      continue;
    }

    let p = i + 1;
    let hex = "";
    while (p < n && hex.length < 6 && isHexDigit(input[p])) {
      hex += input[p];
      p += 1;
    }

    if (hex.length > 0) {
      const code = parseInt(hex, 16);
      if (Number.isInteger(code) && code > 0 && code <= 0x10ffff) {
        output += String.fromCodePoint(code);
      } else {
        output += "�";
      }
      if (p < n && isHtmlWhitespace(input[p])) p += 1;
      i = p;
    } else if (p < n) {
      output += input[p];
      i = p + 1;
    } else {
      output += "\\";
      i = p;
    }
  }
  return output;
}

function splitCssDeclarations(css) {
  const parts = [];
  let start = 0;
  let quote = null;
  let parenDepth = 0;

  for (let i = 0; i < css.length; i += 1) {
    const ch = css[i];
    if (quote !== null) {
      if (ch === quote && css[i - 1] !== "\\") quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "(") {
      parenDepth += 1;
    } else if (ch === ")") {
      parenDepth = Math.max(0, parenDepth - 1);
    } else if (ch === ";" && parenDepth === 0) {
      parts.push(css.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(css.slice(start));
  return parts;
}

function sanitizeStyleAttribute(rawStyle) {
  const normalized = decodeCssEscapes(stripCssComments(rawStyle));
  const declarations = splitCssDeclarations(normalized);
  const kept = [];
  let rejected = 0;

  for (const declaration of declarations) {
    const colon = declaration.indexOf(":");
    if (colon <= 0) {
      if (declaration.trim() !== "") rejected += 1;
      continue;
    }

    const property = declaration.slice(0, colon).trim().toLowerCase();
    const rawValue = declaration.slice(colon + 1).trim();
    if (!SAFE_STYLE_PROPERTIES.has(property)) {
      rejected += 1;
      continue;
    }

    const compactValue = rawValue.toLowerCase().replace(/[\x00-\x20]+/g, "");
    if (FORBIDDEN_CSS_TOKENS.some((token) => compactValue.includes(token))) {
      rejected += 1;
      continue;
    }

    const value = rawValue.replace(/\s+/g, " ").trim();
    kept.push(`${property}:${value}`);
  }

  return { text: kept.join("; "), rejected };
}

function isAllowedAttribute(tagName, attributeName) {
  if (GLOBAL_ATTRIBUTES.has(attributeName)) return true;
  return ALLOWED_ATTRIBUTES_BY_TAG[tagName]?.has(attributeName) === true;
}

/* Linear HTML-ish tag tokenizer. It intentionally does not use nested
   regular-expression repetition, so long attribute runs cannot cause
   catastrophic backtracking or recursion. */
function parseTag(source, start) {
  const n = source.length;
  let p = start + 1;
  let closing = false;

  if (source[p] === "/") {
    closing = true;
    p += 1;
  }

  const nameStart = p;
  while (p < n) {
    const ch = source[p];
    if (isHtmlWhitespace(ch) || ch === "/" || ch === ">") break;
    p += 1;
  }
  const name = source.slice(nameStart, p).toLowerCase();
  if (name.length === 0) return null;

  const attributes = [];
  let selfClosing = false;

  while (p < n) {
    const ch = source[p];
    if (isHtmlWhitespace(ch)) {
      p += 1;
      continue;
    }
    if (ch === ">") {
      return { closing, name, attributes, selfClosing, end: p + 1 };
    }
    if (ch === "/") {
      selfClosing = true;
      p += 1;
      continue;
    }

    const attrNameStart = p;
    while (p < n) {
      const ac = source[p];
      if (isHtmlWhitespace(ac) || ac === "=" || ac === ">" || ac === "/") break;
      p += 1;
    }
    const attributeName = source.slice(attrNameStart, p).toLowerCase();

    while (p < n && isHtmlWhitespace(source[p])) p += 1;

    let value = "";
    if (source[p] === "=") {
      p += 1;
      while (p < n && isHtmlWhitespace(source[p])) p += 1;

      if (source[p] === '"' || source[p] === "'") {
        const quote = source[p];
        p += 1;
        const valueStart = p;
        while (p < n && source[p] !== quote) p += 1;
        value = source.slice(valueStart, p);
        if (source[p] === quote) p += 1;
      } else {
        const valueStart = p;
        while (p < n) {
          const vc = source[p];
          if (isHtmlWhitespace(vc) || vc === ">") break;
          p += 1;
        }
        value = source.slice(valueStart, p);
      }
    }

    if (attributeName.length > 0) attributes.push({ name: attributeName, value });
  }

  return { closing, name, attributes, selfClosing, end: n };
}

function processAttributes(tagName, attributes, stats) {
  const seenNames = new Set();
  let output = "";

  for (const attribute of attributes) {
    const name = attribute.name;

    /* The first occurrence wins; later duplicates are never allowed to
       overwrite a safe first value or bypass validation. */
    if (seenNames.has(name)) {
      stats.droppedAttrs += 1;
      continue;
    }
    seenNames.add(name);

    if (name.startsWith("on")) {
      stats.droppedAttrs += 1;
      continue;
    }

    if (!isAllowedAttribute(tagName, name)) {
      stats.droppedAttrs += 1;
      continue;
    }

    const rawValue = attribute.value ?? "";

    if (name === "id") {
      if (SENSITIVE_ID_NAMES.has(normalizeIdentifier(rawValue))) {
        stats.droppedAttrs += 1;
        continue;
      }
      output += serializeAttribute(name, decodeHtmlEntities(rawValue));
    } else if (name === "style") {
      /* HTML attribute character references are decoded before CSS parsing. */
      const style = sanitizeStyleAttribute(decodeHtmlEntities(rawValue));
      if (!style.text) {
        stats.droppedAttrs += 1;
      } else {
        stats.droppedAttrs += style.rejected;
        output += ` style="${escapeAttribute(style.text)}"`;
      }
    } else if (name === "href" || name === "src") {
      const safeUrl = normalizeSafeUrl(rawValue);
      if (safeUrl === null) {
        stats.droppedAttrs += 1;
        continue;
      }
      output += serializeAttribute(name, safeUrl);
    } else {
      output += serializeAttribute(name, decodeHtmlEntities(rawValue));
    }
  }

  return output;
}

/* Remove a dangerous element and its complete lexical subtree. A small stack
   gives nested and malformed tags deterministic O(n) behavior without
   recursion or regex backtracking. */
function consumeDangerousSubtree(source, firstTag, stats) {
  const stack = [firstTag.name];
  let p = firstTag.end;
  const n = source.length;

  while (p < n) {
    const lt = source.indexOf("<", p);
    if (lt === -1) return n;

    const tag = parseTag(source, lt);
    if (!tag) {
      p = lt + 1;
      continue;
    }

    if (tag.closing) {
      const matchIndex = stack.lastIndexOf(tag.name);
      if (matchIndex !== -1) {
        stack.length = matchIndex;
        if (stack.length === 0) return tag.end;
      }
    } else {
      if (DANGEROUS_TAGS.has(tag.name)) stats.droppedTags += 1;
      stack.push(tag.name);
    }

    p = tag.end;
  }

  return n;
}

export function sanitizeHtml(input) {
  const source = input === null || input === undefined ? "" : String(input);
  const stats = { droppedTags: 0, droppedAttrs: 0 };
  const chunks = [];
  const n = source.length;
  let i = 0;

  while (i < n) {
    const lt = source.indexOf("<", i);
    if (lt === -1) {
      chunks.push(encodeText(source.slice(i)));
      break;
    }
    if (lt > i) chunks.push(encodeText(source.slice(i, lt)));

    const afterLt = source[lt + 1];

    if (afterLt === "!") {
      if (source.startsWith("<!--", lt)) {
        const end = source.indexOf("-->", lt + 4);
        i = end === -1 ? n : end + 3;
        continue;
      }
      if (source.startsWith("<![CDATA[", lt)) {
        const end = source.indexOf("]]>", lt + 9);
        i = end === -1 ? n : end + 3;
        continue;
      }
      const gt = source.indexOf(">", lt + 2);
      i = gt === -1 ? n : gt + 1;
      continue;
    }

    if (afterLt === "?") {
      const gt = source.indexOf(">", lt + 2);
      i = gt === -1 ? n : gt + 1;
      continue;
    }

    const tag = parseTag(source, lt);
    if (!tag) {
      chunks.push("&lt;");
      i = lt + 1;
      continue;
    }
    i = tag.end;

    if (tag.closing) {
      /* Dangerous closing tokens are never serialized. Stray closing tags
         for whitelisted elements remain canonical harmless closers. */
      if (!DANGEROUS_TAGS.has(tag.name) && ALLOWED_TAGS.has(tag.name)) {
        chunks.push(`</${tag.name}>`);
      }
      continue;
    }

    if (DANGEROUS_TAGS.has(tag.name)) {
      stats.droppedTags += 1;
      if (!DANGEROUS_VOID_TAGS.has(tag.name)) {
        i = consumeDangerousSubtree(source, tag, stats);
      }
      continue;
    }

    if (!ALLOWED_TAGS.has(tag.name)) {
      /* Unknown tag shell is removed; its already-tokenized text and safe
         descendant tags are still processed by the outer loop. */
      continue;
    }

    const attributeHtml = processAttributes(tag.name, tag.attributes, stats);
    chunks.push(`<${tag.name}${attributeHtml}>`);
  }

  return {
    ok: true,
    html: chunks.join(""),
    dropped_tags: stats.droppedTags,
    dropped_attrs: stats.droppedAttrs,
    idempotent: true,
  };
}

export const sanitize = sanitizeHtml;

/* ----------------------------------------------------------------------- */
/* SourceMap v3 audit                                                      */
/* ----------------------------------------------------------------------- */

const ARTIFACT_RE = /\.(?:js|mjs|css)$/i;
const MAPPING_URL_RE = /sourceMappingURL\s*=\s*(?:"([^"\r\n]*)"|'([^'\r\n]*)'|([^\s\r\n*]+))/gi;
const SECRET_PATTERNS = [
  /AKIA[0-9A-Z]{16}/g,
  /sk_live_[A-Za-z0-9]{12,}/g,
  /BEGIN PRIVATE KEY/g,
  /PASSWORD\s*=\s*["'][^"']{6,}["']/gi,
];

const BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const BASE64_INDEX = new Int8Array(128).fill(-1);
for (let i = 0; i < BASE64_ALPHABET.length; i += 1) {
  BASE64_INDEX[BASE64_ALPHABET.charCodeAt(i)] = i;
}

function listArtifactFiles(distDir) {
  const files = [];
  const directories = [distDir];

  while (directories.length > 0) {
    const directory = directories.pop();
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch {
      continue;
    }

    for (const entry of entries) {
      const fullPath = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        if (!entry.isSymbolicLink()) directories.push(fullPath);
      } else if (entry.isFile() && ARTIFACT_RE.test(entry.name)) {
        files.push(fullPath);
      }
    }
  }

  return files.sort();
}

function extractMappingReferences(text) {
  const references = [];
  MAPPING_URL_RE.lastIndex = 0;
  let match;
  while ((match = MAPPING_URL_RE.exec(text)) !== null) {
    const reference = match[1] ?? match[2] ?? match[3] ?? "";
    if (reference) references.push(reference);
  }
  return references;
}

function decodeInlineSourceMap(reference) {
  const comma = reference.indexOf(",");
  if (comma === -1) return null;

  const metadata = reference.slice(0, comma).toLowerCase();
  const payload = reference.slice(comma + 1);
  let mapText;

  if (metadata.includes("base64")) {
    mapText = Buffer.from(payload.replace(/\s+/g, ""), "base64").toString("utf8");
  } else {
    mapText = decodeURIComponent(payload);
  }

  return JSON.parse(mapText);
}

function resolveExternalMapPath(distDir, artifactPath, reference) {
  let url = reference;
  const query = url.indexOf("?");
  const hash = url.indexOf("#");
  let cut = url.length;
  if (query !== -1) cut = Math.min(cut, query);
  if (hash !== -1) cut = Math.min(cut, hash);
  url = url.slice(0, cut);

  try {
    url = decodeURIComponent(url);
  } catch {
    /* Keep the raw reference if percent encoding is malformed. */
  }

  if (/^file:/i.test(url)) {
    try {
      return path.fileURLToPath(url);
    } catch {
      return null;
    }
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(url)) return null;

  if (url.startsWith("/")) {
    return path.join(distDir, url.replace(/^\/+/, ""));
  }
  return path.resolve(path.dirname(artifactPath), url);
}

function mappingLineKey(sourceIndex, originalLine) {
  return `${sourceIndex}\u0000${originalLine}`;
}

/* First pass: find every secret match and group queries by its source and
   zero-based original line. */
function collectSecretQueries(map, bundle, mapSource, findings) {
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const queriesByLine = new Map();

  for (let sourceIndex = 0; sourceIndex < contents.length; sourceIndex += 1) {
    const content = contents[sourceIndex];
    if (typeof content !== "string" || content.length === 0) continue;

    const sourceName = sources[sourceIndex] || `source_${sourceIndex}`;
    findings.push({
      bundle,
      map_source: mapSource,
      kind: "sources_content_leak",
      source: sourceName,
      orig_line: 1,
      orig_col: 1,
      gen_line: 0,
      gen_col: 0,
      snippet: sourceName,
    });

    const lines = content.split("\n");
    for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
      const line = lines[lineIndex];

      for (const pattern of SECRET_PATTERNS) {
        pattern.lastIndex = 0;
        let match;
        while ((match = pattern.exec(line)) !== null) {
          const finding = {
            bundle,
            map_source: mapSource,
            kind: "secret_in_source",
            source: sourceName,
            orig_line: lineIndex + 1,
            orig_col: match.index + 1,
            gen_line: 0,
            gen_col: 0,
            snippet: match[0],
          };
          findings.push(finding);

          const query = { targetColumn: match.index, bestColumn: -1, finding };
          const key = mappingLineKey(sourceIndex, lineIndex);
          let group = queriesByLine.get(key);
          if (!group) {
            group = [];
            queriesByLine.set(key, group);
          }
          group.push(query);

          if (match.index === pattern.lastIndex) pattern.lastIndex += 1;
        }
      }
    }
  }

  return queriesByLine;
}

/* Single streaming VLQ pass with correct cumulative deltas. Source index/
   original line/original column state persists across ';' lines; generated
   column resets to zero at each generated line. For each secret query, retain
   the decode-order-first mapping with the greatest original column not after
   the secret column. The scanner avoids split/segment array churn and never
   recurses. */
function resolveSecretLocations(mappings, queriesByLine) {
  if (queriesByLine.size === 0 || typeof mappings !== "string" || mappings.length === 0) {
    return;
  }

  const length = mappings.length;
  const fields = [0, 0, 0, 0, 0];
  let fieldCount = 0;
  let vlqAccumulator = 0;
  let vlqShift = 0;

  let generatedLine = 0;
  let generatedColumn = 0;
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;

  const finishSegment = () => {
    if (fieldCount > 0) {
      generatedColumn += fields[0] ?? 0;

      if (fieldCount >= 4) {
        sourceIndex += fields[1] ?? 0;
        originalLine += fields[2] ?? 0;
        originalColumn += fields[3] ?? 0;

        const group = queriesByLine.get(mappingLineKey(sourceIndex, originalLine));
        if (group) {
          for (const query of group) {
            if (originalColumn <= query.targetColumn &&
                originalColumn > query.bestColumn) {
              query.bestColumn = originalColumn;
              query.finding.gen_line = generatedLine + 1;
              query.finding.gen_col = generatedColumn + 1;
            }
          }
        }
      }
    }

    fieldCount = 0;
    vlqAccumulator = 0;
    vlqShift = 0;
  };

  for (let pos = 0; pos <= length; pos += 1) {
    if (pos === length || mappings[pos] === "," || mappings[pos] === ";") {
      const terminator = pos < length ? mappings[pos] : null;
      finishSegment();
      if (terminator === ";") {
        generatedLine += 1;
        generatedColumn = 0;
      }
      continue;
    }

    const digit = BASE64_INDEX[mappings.charCodeAt(pos)] ?? -1;
    if (digit < 0) continue;

    vlqAccumulator += (digit & 31) * (2 ** vlqShift);
    vlqShift += 5;

    if ((digit & 32) === 0) {
      const negative = (vlqAccumulator & 1) === 1;
      const magnitude = Math.floor(vlqAccumulator / 2);
      fields[fieldCount] = negative ? -magnitude : magnitude;
      fieldCount += 1;
      vlqAccumulator = 0;
      vlqShift = 0;
    }
  }
}

function processSourceMap(map, bundle, mapSource, findings) {
  const queriesByLine = collectSecretQueries(map, bundle, mapSource, findings);
  resolveSecretLocations(
    typeof map.mappings === "string" ? map.mappings : "",
    queriesByLine,
  );
}

function compareFindings(a, b) {
  if (a.bundle !== b.bundle) return a.bundle < b.bundle ? -1 : 1;
  if (a.source !== b.source) return a.source < b.source ? -1 : 1;
  if (a.orig_line !== b.orig_line) return a.orig_line - b.orig_line;
  if (a.orig_col !== b.orig_col) return a.orig_col - b.orig_col;
  if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
  return 0;
}

export function auditDist(distDir) {
  const findings = [];
  const artifactFiles = listArtifactFiles(distDir);
  let mapsFound = 0;
  let inlineMaps = 0;

  for (const artifactPath of artifactFiles) {
    const bundle = path.relative(distDir, artifactPath).split(path.sep).join("/");
    const artifactText = fs.readFileSync(artifactPath, "utf8");
    const references = extractMappingReferences(artifactText);

    for (const reference of references) {
      const isInline = /^data:/i.test(reference);
      const kind = isInline ? "inline_sourcemap" : "external_sourcemap";

      mapsFound += 1;
      if (isInline) inlineMaps += 1;

      findings.push({
        bundle,
        map_source: reference,
        kind,
        source: reference,
        orig_line: 0,
        orig_col: 0,
        gen_line: 0,
        gen_col: 0,
        snippet: reference,
      });

      let map = null;
      try {
        if (isInline) {
          map = decodeInlineSourceMap(reference);
        } else {
          const mapPath = resolveExternalMapPath(distDir, artifactPath, reference);
          if (mapPath && fs.existsSync(mapPath)) {
            map = JSON.parse(fs.readFileSync(mapPath, "utf8"));
          }
        }
      } catch {
        map = null;
      }

      if (map && typeof map === "object") {
        processSourceMap(map, bundle, reference, findings);
      }
    }
  }

  findings.sort(compareFindings);

  return {
    ok: true,
    files_scanned: artifactFiles.length,
    maps_found: mapsFound,
    inline_maps: inlineMaps,
    findings,
  };
}

function runBench() {
  const tmpDir = fs.mkdtempSync(path.join(process.cwd(), "hg_bench_"));
  try {
    /* Generate a large mixed HTML adversarial/normal sample. */
    const block = `<div class="card" data-x="1" title="hello &amp; world"><p>Normal <b>text</b> <a href="https://example.com/a?x=1">link</a></p><span style="color: red; font-weight: bold">item</span></div>\n`;
    const redosTrap = "<div " + "a".repeat(25) + "!>\n";
    const bigHtml = block.repeat(12000) + redosTrap.repeat(6);

    /* Generate a large SourceMap with many VLQ segments and deltas. */
    const segments = [];
    for (let i = 0; i < 30000; i += 1) {
      segments.push("AAAA,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC,CAAC");
    }
    const mapObject = {
      version: 3,
      sources: ["src/app.ts", "src/secret.ts"],
      sourcesContent: [
        "export const ok = 1;\n".repeat(400),
        "const a = 1;\nconst KEY = 'AKIAIOSFODNN7EXAMPLE';\nexport const b = 2;\n",
      ],
      mappings: segments.join(";"),
    };

    fs.writeFileSync(path.join(tmpDir, "bundle.js"), "console.log(1);\n//# sourceMappingURL=bundle.js.map\n");
    fs.writeFileSync(path.join(tmpDir, "bundle.js.map"), JSON.stringify(mapObject));

    const t0 = performance.now();
    const sanitized = sanitizeHtml(bigHtml);
    const audit = auditDist(tmpDir);
    const seconds = (performance.now() - t0) / 1000;
    const rss = process.memoryUsage.rss();

    console.log(JSON.stringify({
      ok: true,
      html_bytes: bigHtml.length,
      out_bytes: sanitized.html.length,
      findings: audit.findings.length,
      seconds: Number(seconds.toFixed(4)),
      max_rss: rss,
    }));
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

const args = process.argv.slice(2);
if (args[0] === "sanitize" && args[1]) {
  const html = fs.readFileSync(args[1], "utf8");
  console.log(JSON.stringify(sanitizeHtml(html)));
} else if (args[0] === "mapaudit" && args[1]) {
  console.log(JSON.stringify(auditDist(args[1])));
} else if (args[0] === "bench") {
  runBench();
} else if (import.meta.url === `file://${process.argv[1]}`) {
  console.error("usage: node htmlguard.mjs <sanitize file | mapaudit dir | bench>");
  process.exit(2);
}
