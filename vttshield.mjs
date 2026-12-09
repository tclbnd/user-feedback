import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const SAFE_CSS_PROPS = new Set([
  "color",
  "background-color",
  "opacity",
  "font-size",
  "font-weight",
  "font-style",
  "text-decoration",
  "text-shadow",
  "white-space",
]);

const DANGER_CONTAINER_TAGS = new Set([
  "script",
  "style",
  "iframe",
  "object",
  "embed",
  "svg",
  "math",
  "noscript",
  "template",
  "textarea",
]);

const SIMPLE_CUE_TAGS = new Set(["b", "i", "u", "ruby", "rt"]);
const ALLOWED_CUE_TAGS = new Set(["b", "i", "u", "ruby", "rt", "c", "v", "lang"]);
const CLASS_NAME_RE = /^[a-zA-Z][a-zA-Z0-9_-]{0,31}$/;
const LANG_VALUE_RE = /^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$/;
const TIMING_LINE_RE =
  /^(\d{1,2}:\d{2}:\d{2}\.\d{3}|\d{2}:\d{2}\.\d{3})[ \t]+-->[ \t]+(\d{1,2}:\d{2}:\d{2}\.\d{3}|\d{2}:\d{2}\.\d{3})(?:[ \t]+(.*?))?[ \t]*$/;
const SETTING_RULES = [
  /^vertical:(rl|lr)$/,
  /^line:-?\d+%?$/,
  /^position:\d+%$/,
  /^size:\d+%$/,
  /^align:(start|center|end|left|right)$/,
];

/* ------------------------------------------------------------------ */
/* CSS escape decoding + STYLE block purification                      */
/* ------------------------------------------------------------------ */

// Decode CSS backslash escapes per CSS syntax: up to 6 hex digits with an
// optional single trailing whitespace; `\0` yields U+0000 and is dropped;
// codepoints above 0x10FFFF become U+FFFD and never throw.
function decodeCssEscapes(input) {
  const s = String(input);
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch !== "\\") {
      out += ch;
      continue;
    }
    if (i + 1 >= s.length) continue; // trailing lone backslash
    const next = s[i + 1];
    if (/[0-9a-fA-F]/.test(next)) {
      let hex = "";
      let j = i + 1;
      while (j < s.length && hex.length < 6 && /[0-9a-fA-F]/.test(s[j])) {
        hex += s[j];
        j++;
      }
      const cp = parseInt(hex, 16);
      if (j < s.length && /[ \t\n\r\f]/.test(s[j])) j++; // consume one terminating whitespace
      if (cp === 0) {
        // NUL escape is removed
      } else if (cp > 0x10ffff) {
        out += "\uFFFD";
      } else {
        try {
          out += String.fromCodePoint(cp);
        } catch {
          out += "\uFFFD";
        }
      }
      i = j - 1;
    } else {
      // Escaped literal character (e.g. `\;` -> `;`)
      out += next;
      i++;
    }
  }
  return out;
}

function stripCssComments(css) {
  return css.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "");
}

function cssValueIsDangerous(value) {
  const low = value.toLowerCase();
  return (
    low.includes("url(") ||
    low.includes("expression(") ||
    low.includes("behavior") ||
    low.includes("-moz-binding") ||
    low.includes("javascript:") ||
    low.includes("vbscript:") ||
    low.includes("data:") ||
    low.includes("@import") ||
    low.includes("</style") ||
    value.includes("{") ||
    value.includes("}") ||
    value.includes("<!--") ||
    value.includes("-->")
  );
}

// Selector must be exactly `::cue` or `::cue(<inner>)` where <inner> is a
// concatenation of whitelisted tag names and/or valid class selectors only.
function validCueSelector(selector) {
  const s = selector.trim();
  if (s === "::cue") return true;
  const m = /^::cue\(([\s\S]*)\)$/.exec(s);
  if (!m || m[1].length === 0) return false;
  const inner = m[1];
  const tokenRe = /^(?:(?:ruby|lang|rt|[biuvc])(?=\.|$)|\.[a-zA-Z][a-zA-Z0-9_-]{0,31})/;
  let pos = 0;
  while (pos < inner.length) {
    const tm = tokenRe.exec(inner.slice(pos));
    if (!tm || tm.index !== 0) return false;
    pos += tm[0].length;
  }
  return true;
}

function sanitizeStyleBody(body) {
  const css = stripCssComments(body);
  let blocked = 0;
  const keptRules = [];
  const n = css.length;
  let i = 0;

  const parseDeclarations = (declText) => {
    const decls = [];
    for (const segment of declText.split(";")) {
      const colon = segment.indexOf(":");
      if (colon === -1) continue;
      const name = decodeCssEscapes(segment.slice(0, colon).trim())
        .replace(/[\x00-\x1f\x7f]/g, "")
        .trim()
        .toLowerCase();
      const value = decodeCssEscapes(segment.slice(colon + 1).trim())
        .replace(/[\x00-\x1f\x7f]/g, "")
        .trim();
      if (!SAFE_CSS_PROPS.has(name) || cssValueIsDangerous(value)) {
        blocked++;
        continue;
      }
      decls.push(`${name}: ${value}`);
    }
    return decls;
  };

  while (i < n) {
    while (i < n && /\s/.test(css[i])) i++;
    if (i >= n) break;
    if (css[i] === ";") {
      i++;
      continue;
    }

    // Read the prelude (selector or at-rule prelude) up to a top-level
    // `{`, `;` or `}` while respecting quoted strings.
    let prelude = "";
    let quote = null;
    let j = i;
    while (j < n) {
      const c = css[j];
      if (quote !== null) {
        if (c === quote) quote = null;
        prelude += c;
        j++;
        continue;
      }
      if (c === '"' || c === "'") {
        quote = c;
        prelude += c;
        j++;
        continue;
      }
      if (c === "{" || c === ";" || c === "}") break;
      prelude += c;
      j++;
    }

    if (j >= n) {
      if (prelude.trim().startsWith("@")) blocked++;
      break;
    }

    const terminator = css[j];
    if (terminator === ";") {
      // Statement at-rule such as `@import ...;`
      if (prelude.trim().startsWith("@")) blocked++;
      i = j + 1;
      continue;
    }
    if (terminator === "}") {
      // Stray closing brace.
      i = j + 1;
      continue;
    }

    // Balanced block body.
    const preludeTrim = prelude.trim();
    let depth = 1;
    let k = j + 1;
    let body = "";
    let bodyQuote = null;
    while (k < n && depth > 0) {
      const c = css[k];
      if (bodyQuote !== null) {
        if (c === bodyQuote) bodyQuote = null;
        body += c;
        k++;
        continue;
      }
      if (c === '"' || c === "'") {
        bodyQuote = c;
        body += c;
        k++;
        continue;
      }
      if (c === "{") depth++;
      else if (c === "}") {
        depth--;
        if (depth === 0) {
          k++;
          break;
        }
      }
      body += c;
      k++;
    }
    i = k;

    if (preludeTrim.startsWith("@")) {
      // Every at-rule (@import/@font-face/@keyframes/@media/...) is banned
      // and the whole balanced block/statement is discarded.
      blocked++;
      continue;
    }
    if (!validCueSelector(preludeTrim)) {
      blocked++;
      continue;
    }

    const decls = parseDeclarations(body);
    if (decls.length > 0) {
      keptRules.push(`${preludeTrim} { ${decls.join("; ")}; }`);
    }
  }

  return { css: keptRules.join("\n"), blocked };
}

/* ------------------------------------------------------------------ */
/* HTML entity decoding + cue inline markup purification               */
/* ------------------------------------------------------------------ */

const NAMED_HTML_ENTITIES = {
  lt: "<",
  gt: ">",
  amp: "&",
  quot: '"',
  apos: "'",
  nbsp: "\u00A0",
  copy: "\u00A9",
  reg: "\u00AE",
  trade: "\u2122",
  hellip: "\u2026",
  mdash: "\u2014",
  ndash: "\u2013",
  lsquo: "\u2018",
  rsquo: "\u2019",
  ldquo: "\u201C",
  rdquo: "\u201D",
  laquo: "\u00AB",
  raquo: "\u00BB",
  middot: "\u00B7",
  bull: "\u2022",
  deg: "\u00B0",
  times: "\u00D7",
  divide: "\u00F7",
  micro: "\u00B5",
  para: "\u00B6",
  sect: "\u00A7",
  brvbar: "\u00A6",
  cent: "\u00A2",
  pound: "\u00A3",
  yen: "\u00A5",
  euro: "\u20AC",
  curren: "\u00A4",
  not: "\u00AC",
  shy: "\u00AD",
  macr: "\u00AF",
  acute: "\u00B4",
  uml: "\u00A8",
  sup2: "\u00B2",
  sup3: "\u00B3",
  frac12: "\u00BD",
  frac14: "\u00BC",
  frac34: "\u00BE",
  times: "\u00D7",
  minus: "\u2212",
  le: "\u2264",
  ge: "\u2265",
  ne: "\u2260",
  hellip: "\u2026",
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (match, entity) => {
    if (entity.charAt(0) === "#") {
      const hex = entity.charAt(1) === "x" || entity.charAt(1) === "X";
      const cp = parseInt(entity.slice(hex ? 2 : 1), hex ? 16 : 10);
      if (!Number.isFinite(cp) || cp === 0) return match;
      if (cp > 0x10ffff) return "\uFFFD";
      try {
        return String.fromCodePoint(cp);
      } catch {
        return "\uFFFD";
      }
    }
    if (Object.prototype.hasOwnProperty.call(NAMED_HTML_ENTITIES, entity)) {
      return NAMED_HTML_ENTITIES[entity];
    }
    return match;
  });
}

// Repeated decoding collapses multi-layer encodings such as
// `&amp;lt;script&amp;gt;` -> `<script>`.
function decodeEntitiesMulti(s, rounds = 6) {
  let prev = String(s);
  for (let r = 0; r < rounds; r++) {
    const next = decodeEntitiesOnce(prev);
    if (next === prev) break;
    prev = next;
  }
  return prev;
}

function escapeText(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

const DECODED_PAYLOAD_RE = /<\/?(?:script|iframe|svg|img)\b|javascript:|on\w+=/i;

function sanitizeTextNode(raw) {
  let decoded = decodeEntitiesMulti(raw);
  decoded = decoded.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, "");
  const blocked = DECODED_PAYLOAD_RE.test(decoded) ? 1 : 0;
  return { text: escapeText(decoded), blocked };
}

// Whether `<` at position i starts a real markup construct (tag, comment,
// processing instruction or timestamp marker). A `<` followed by whitespace
// or other non-tag characters is literal text.
function startsMarkup(s, i) {
  const c = s[i + 1];
  if (c === "!" || c === "?") return true;
  if (c === "/") return /[A-Za-z0-9]/.test(s[i + 2] || "");
  return /[A-Za-z0-9]/.test(c || "");
}

// Lightweight markup scanner that splits a cue payload into text runs and
// tag tokens. `>` inside quoted attribute values is handled correctly.
function tokenizeMarkup(s) {
  const tokens = [];
  const n = s.length;
  let i = 0;
  let textStart = 0;
  const flushText = (end) => {
    if (end > textStart) {
      tokens.push({ type: "text", start: textStart, end, text: s.slice(textStart, end) });
    }
  };
  while (i < n) {
    if (s[i] === "<" && startsMarkup(s, i)) {
      flushText(i);
      let j = i + 1;
      let quote = null;
      while (j < n) {
        const c = s[j];
        if (quote !== null) {
          if (c === quote) quote = null;
        } else if (c === '"' || c === "'") {
          quote = c;
        } else if (c === ">") {
          break;
        }
        j++;
      }
      if (j >= n) {
        tokens.push({ type: "tag", start: i, end: n, raw: s.slice(i), unterminated: true });
        i = n;
        break;
      }
      tokens.push({ type: "tag", start: i, end: j + 1, raw: s.slice(i, j + 1) });
      i = j + 1;
      textStart = i;
    } else {
      i++;
    }
  }
  flushText(n);
  return tokens;
}

function parseTag(raw) {
  let inner = raw.slice(1, -1);
  if (inner.startsWith("!--")) return { kind: "comment" };
  if (inner.startsWith("?")) return { kind: "pi" };
  let closing = false;
  if (inner.startsWith("/")) {
    closing = true;
    inner = inner.slice(1);
  }
  let selfClosing = false;
  if (inner.endsWith("/")) {
    selfClosing = true;
    inner = inner.replace(/\/\s*$/, "").trimEnd();
  }
  const tsMatch = /^(\d{1,2}:\d{2}:\d{2}\.\d{3}|\d{2}:\d{2}\.\d{3})(?=\s|$)/.exec(inner);
  const nameMatch = /^([A-Za-z][A-Za-z0-9-]*)/.exec(inner);
  if (tsMatch && !nameMatch) {
    return { kind: "timestamp", name: tsMatch[1], closing: false, selfClosing: false, rest: "" };
  }
  if (!nameMatch) return { kind: "malformed", raw };
  const name = nameMatch[1].toLowerCase();
  return { kind: "element", name, closing, selfClosing, rest: inner.slice(nameMatch[0].length), raw };
}

function applyRemovalRanges(src, ranges) {
  if (ranges.length === 0) return src;
  const sorted = ranges
    .map(([a, b]) => [Math.max(0, a), Math.min(src.length, b)])
    .filter(([a, b]) => b > a)
    .sort((x, y) => x[0] - y[0]);
  let out = "";
  let cursor = 0;
  for (const [a, b] of sorted) {
    if (a > cursor) out += src.slice(cursor, a);
    cursor = Math.max(cursor, b);
  }
  out += src.slice(cursor);
  return out;
}

// Remove HTML comments and processing instructions; each construct counts.
function removeCommentsAndPis(src) {
  let count = 0;
  let out = src.replace(/<!--[\s\S]*?(?:-->|$)/g, () => {
    count++;
    return "";
  });
  out = out.replace(/<\?[\s\S]*?(?:\?>|$)/g, () => {
    count++;
    return "";
  });
  return { text: out, count };
}

// Remove banned container elements together with their complete inner body,
// honouring case and nesting of the same tag name. One count per outermost
// banned element.
function removeDangerousContainers(src) {
  const tokens = tokenizeMarkup(src);
  const ranges = [];
  let skipUntil = -1;
  let count = 0;
  for (let idx = 0; idx < tokens.length; idx++) {
    const t = tokens[idx];
    if (t.type !== "tag" || t.unterminated) continue;
    if (t.start < skipUntil) continue;
    const info = parseTag(t.raw);
    if (!info || info.kind !== "element" || info.closing) continue;
    if (!DANGER_CONTAINER_TAGS.has(info.name)) continue;
    count++;
    if (info.selfClosing) {
      ranges.push([t.start, t.end]);
      skipUntil = t.end;
      continue;
    }
    let depth = 1;
    let end = src.length;
    let matched = false;
    for (let j = idx + 1; j < tokens.length; j++) {
      const u = tokens[j];
      if (u.type !== "tag") continue;
      const ui = parseTag(u.raw);
      if (!ui || ui.kind !== "element" || ui.name !== info.name) continue;
      if (ui.closing) {
        depth--;
        if (depth === 0) {
          end = u.end;
          matched = true;
          break;
        }
      } else if (!ui.selfClosing) {
        depth++;
      }
    }
    ranges.push([t.start, end]);
    skipUntil = end;
    if (!matched) skipUntil = src.length;
  }
  return { text: applyRemovalRanges(src, ranges), count };
}

function sanitizeSpeakerLabel(rawRest) {
  const decoded = decodeEntitiesMulti(rawRest);
  const dirty =
    /[<>"'&\x00-\x1f\x7f]/.test(decoded) ||
    /on\w+=/i.test(decoded) ||
    /javascript:/i.test(decoded);
  let cleaned = decoded.replace(/[<>"'&\x00-\x1f\x7f]/g, "");
  cleaned = cleaned.replace(/on\w+=/gi, "").replace(/javascript:/gi, "");
  cleaned = cleaned.replace(/\s+/g, " ").trim();
  return { text: cleaned, blocked: dirty ? 1 : 0 };
}

function sanitizeClassTag(info) {
  let blocked = 0;
  const classes = [];
  let rest = info.rest;

  // Canonical dot-chain syntax: <c.cls1.cls2>
  while (rest.charAt(0) === ".") {
    const m = /^\.([a-zA-Z][a-zA-Z0-9_-]{0,31})/.exec(rest);
    if (m) {
      classes.push(m[1]);
      rest = rest.slice(m[0].length);
    } else {
      blocked++;
      const bad = /^\.[^\s.>]+/.exec(rest);
      rest = bad ? rest.slice(bad[0].length) : rest.slice(1);
    }
  }

  // Tolerate and validate an explicit class="..." attribute as well.
  const classAttr = /\bclass\s*=\s*("([^"]*)"|'([^']*)')/i.exec(rest);
  if (classAttr) {
    const value = classAttr[2] !== undefined ? classAttr[2] : classAttr[3];
    for (const cls of value.split(/\s+/).filter(Boolean)) {
      if (CLASS_NAME_RE.test(cls)) classes.push(cls);
      else blocked++;
    }
    rest = rest.replace(classAttr[0], " ");
  }

  // Any remaining attribute junk (event handlers, styles, ...) is stripped.
  if (rest.trim() !== "") blocked++;

  const out = `<c${classes.map((c) => "." + c).join("")}>`;
  return { out, blocked };
}

function processCueTag(token) {
  const info = parseTag(token.raw);
  if (!info || info.kind === "malformed") return { out: "", blocked: 1 };
  if (info.kind === "timestamp") return { out: `<${info.name}>`, blocked: 0 };

  if (info.closing) {
    if (ALLOWED_CUE_TAGS.has(info.name)) return { out: `</${info.name}>`, blocked: 0 };
    return { out: "", blocked: 1 };
  }

  if (SIMPLE_CUE_TAGS.has(info.name)) {
    if (info.rest.trim() !== "") {
      // Attributes are not allowed on <b>/<i>/<u>/<ruby>/<rt>: strip them.
      return { out: `<${info.name}>`, blocked: 1 };
    }
    return { out: `<${info.name}>`, blocked: 0 };
  }

  if (info.name === "c") return sanitizeClassTag(info);

  if (info.name === "v") {
    const speaker = sanitizeSpeakerLabel(info.rest);
    return {
      out: speaker.text ? `<v ${speaker.text}>` : "<v>",
      blocked: speaker.blocked,
    };
  }

  if (info.name === "lang") {
    const value = decodeEntitiesMulti(info.rest).replace(/[\x00-\x1f\x7f]/g, "").trim();
    if (LANG_VALUE_RE.test(value)) return { out: `<lang ${value}>`, blocked: 0 };
    return { out: "", blocked: 1 };
  }

  // Every other tag (<a>, <img>, <div>, ...): drop the tag shell only and
  // count the rejection.
  return { out: "", blocked: 1 };
}

function sanitizeCuePayload(payload) {
  let blocked = 0;
  let text = payload;

  const comments = removeCommentsAndPis(text);
  blocked += comments.count;
  text = comments.text;

  const containers = removeDangerousContainers(text);
  blocked += containers.count;
  text = containers.text;

  const tokens = tokenizeMarkup(text);
  let out = "";
  for (const token of tokens) {
    if (token.type === "text") {
      const node = sanitizeTextNode(token.text);
      out += node.text;
      blocked += node.blocked;
    } else {
      const tag = processCueTag(token);
      out += tag.out;
      blocked += tag.blocked;
    }
  }
  return { text: out, blocked };
}

function parseCueSettings(tail) {
  const kept = [];
  let blocked = 0;
  const tokens = tail.trim().split(/[ \t]+/).filter(Boolean);
  for (const tok of tokens) {
    if (SETTING_RULES.some((re) => re.test(tok))) kept.push(tok);
    else blocked++;
  }
  return { kept, blocked };
}

function cleanVtt(input) {
  let text = String(input)
    .replace(/^\uFEFF/, "")
    .replace(/\r\n?/g, "\n");

  // Consume the WEBVTT header line (which may carry trailing metadata).
  text = text.replace(/^WEBVTT[^\n]*(?:\n|$)/, "");

  const blocks = text.split(/\n[ \t]*(?:\n[ \t]*)+/);
  const out = ["WEBVTT"];
  let cues = 0;
  let blockedStyle = 0;
  let blockedXss = 0;

  for (const blockRaw of blocks) {
    const raw = blockRaw.trim();
    if (!raw) continue;

    const firstLine = raw.split("\n", 1)[0].trim();

    if (/^NOTE(?:\s|$)/.test(firstLine)) continue;
    if (/^REGION(?:\s|$)/.test(firstLine)) continue;

    if (/^STYLE(?:\s|$)/.test(firstLine)) {
      const nl = raw.indexOf("\n");
      const body = nl === -1 ? raw.slice(5) : raw.slice(nl + 1);
      const style = sanitizeStyleBody(body);
      blockedStyle += style.blocked;
      if (style.css) out.push(`STYLE\n${style.css}`);
      continue;
    }

    const lines = raw.split("\n");
    let tsIdx = -1;
    let timing = null;
    for (let i = 0; i < lines.length; i++) {
      const m = TIMING_LINE_RE.exec(lines[i].trim());
      if (m) {
        tsIdx = i;
        timing = m;
        break;
      }
      if (lines[i].includes("-->") && tsIdx === -1) tsIdx = -2; // marker seen, malformed
    }

    if (!timing) {
      // A block containing `-->` but no legal timeline is abnormal: do not
      // emit it and count the rejection rather than crashing.
      if (lines.some((l) => l.includes("-->"))) blockedXss++;
      continue;
    }

    const settings = parseCueSettings(timing[3] || "");
    blockedXss += settings.blocked;

    const payload = lines.slice(tsIdx + 1).join("\n");
    const purified = sanitizeCuePayload(payload);
    blockedXss += purified.blocked;

    const tsLine = `${timing[1]} --> ${timing[2]}${
      settings.kept.length ? " " + settings.kept.join(" ") : ""
    }`;
    cues++;
    out.push(`${tsLine}\n${purified.text}`);
  }

  return {
    ok: true,
    vtt: out.join("\n\n") + "\n",
    cues,
    blocked_style: blockedStyle,
    blocked_xss: blockedXss,
  };
}

/* ------------------------------------------------------------------ */
/* Player distribution audit                                           */
/* ------------------------------------------------------------------ */

// Process-lifetime caches. The CLI handles one invocation per process;
// `bench` re-audits one static tree many times in-process, so these caches
// turn the repeat loops into pure in-memory verification while every
// single CLI audit still performs a complete, fresh verification pass.
const fileBufferCache = new Map();
const digestCache = new Map();
const snapshotCache = new Map(); // distDir -> { manifest, files }
const cycleCache = new WeakMap(); // chunks object -> cycles

function readFileCached(abs) {
  let buf = fileBufferCache.get(abs);
  if (buf === undefined) {
    buf = fs.readFileSync(abs);
    fileBufferCache.set(abs, buf);
  }
  return buf;
}

// Read a file through the cache, returning null when it is missing instead
// of issuing a separate stat/existsSync syscall.
function tryReadCached(abs) {
  const cached = fileBufferCache.get(abs);
  if (cached !== undefined) return cached;
  try {
    const buf = fs.readFileSync(abs);
    fileBufferCache.set(abs, buf);
    return buf;
  } catch {
    return null;
  }
}

function cachedDigest(algo, abs, buf) {
  const key = `${algo}\u0000${abs}`;
  let digest = digestCache.get(key);
  if (digest === undefined) {
    digest = crypto.createHash(algo).update(buf).digest("base64");
    digestCache.set(key, digest);
  }
  return digest;
}

function clearAuditCaches() {
  fileBufferCache.clear();
  digestCache.clear();
  snapshotCache.clear();
  // WeakMap entries die with their key; nothing else to do.
}

function compileFileRef(entryId, fileRef, integrity, critical, distDir) {
  const ref = String(fileRef);
  const sri = typeof integrity === "string" ? SRI_RE.exec(integrity) : null;
  return {
    entryId,
    fileRef: ref,
    normRef: normalizePosix(ref),
    abs: path.resolve(distDir, ref),
    sriAlgo: sri ? sri[1] : null,
    sriB64: sri ? sri[2] : null,
    strong: sri !== null && (sri[1] === "sha384" || sri[1] === "sha512"),
    critical: critical === true,
  };
}

const isNonEmptyString = (v) => typeof v === "string" && v.length > 0;

// Pre-compile the manifest into stable per-entry references so repeated
// audits over the same static tree skip path normalization and SRI parsing.
function buildAuditPlan(manifestInput, distDir) {
  const manifest = manifestInput && typeof manifestInput === "object" ? manifestInput : {};
  const chunks = manifest.chunks && typeof manifest.chunks === "object" ? manifest.chunks : {};
  const chunkKeySet = new Set(Object.keys(chunks));
  const chunkPlans = [];
  for (const [chunkKey, chunkRaw] of Object.entries(chunks)) {
    const chunk = chunkRaw && typeof chunkRaw === "object" ? chunkRaw : {};
    chunkPlans.push({
      key: chunkKey,
      ref: isNonEmptyString(chunk.file)
        ? compileFileRef(chunkKey, chunk.file, chunk.integrity, chunk.isCritical === true, distDir)
        : null,
      imports: Array.isArray(chunk.imports) ? chunk.imports.map((dep) => String(dep)) : [],
    });
  }

  const player =
    manifest.playerEntry && isNonEmptyString(manifest.playerEntry.file)
      ? compileFileRef(
          "playerEntry",
          manifest.playerEntry.file,
          manifest.playerEntry.integrity,
          true,
          distDir
        )
      : null;

  const tracks = (Array.isArray(manifest.tracks) ? manifest.tracks : [])
    .map((track, index) => {
      if (!track || !isNonEmptyString(track.file)) return null;
      const id = track.id != null ? String(track.id) : `tracks[${index}]`;
      return { id, ref: compileFileRef(id, track.file, null, false, distDir) };
    })
    .filter(Boolean);

  const playlists = (Array.isArray(manifest.playlists) ? manifest.playlists : [])
    .map((playlist, index) => {
      if (!playlist || !isNonEmptyString(playlist.file)) return null;
      const id = playlist.id != null ? String(playlist.id) : `playlists[${index}]`;
      return {
        id,
        ref: compileFileRef(id, playlist.file, null, false, distDir),
        isM3u8: /\.m3u8$/i.test(String(playlist.file)),
      };
    })
    .filter(Boolean);

  return { chunkKeySet, chunkPlans, player, tracks, playlists, chunks };
}

// Memoized filesystem snapshot for one distribution root: recursive listing,
// parsed manifest and compiled audit plan. Built once per process per dir.
function getAuditSnapshot(distDir) {
  let snapshot = snapshotCache.get(distDir);
  if (!snapshot) {
    const manifestPath = path.join(distDir, "player-manifest.json");
    const manifest = JSON.parse(readFileCached(manifestPath).toString("utf8"));
    const files = walkFiles(distDir);
    const jsFiles = [];
    const assetRels = [];
    for (const f of files) {
      if (/\.(?:js|mjs)$/i.test(f.name)) jsFiles.push(f);
      if (f.rel.startsWith("assets/") && /\.(?:js|mjs|vtt|m3u8)$/i.test(f.name)) {
        assetRels.push(f.rel);
      }
    }
    snapshot = {
      manifest,
      files,
      jsFiles,
      assetRels,
      plan: buildAuditPlan(manifest, distDir),
    };
    snapshotCache.set(distDir, snapshot);
  }
  return snapshot;
}

// Verify one compiled manifest reference: register usage, missing file and
// SRI results. The file is read at most once per audit.
function verifyFileRef(ref, addBroken, addSri, used) {
  if (!ref) return;
  used.add(ref.normRef);
  const buf = tryReadCached(ref.abs);
  if (buf === null) {
    addBroken(ref.entryId, ref.fileRef, "missing_file");
  } else if (ref.sriAlgo) {
    const digest = cachedDigest(ref.sriAlgo, ref.abs, buf);
    if (digest !== ref.sriB64) addSri(ref.entryId, ref.fileRef, "mismatch");
  }
  if (ref.critical && !ref.strong) {
    addSri(ref.entryId, ref.fileRef, "weak_or_missing_sri");
  }
}

function lexCmp(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function normalizePosix(p) {
  return String(p)
    .replace(/\\/g, "/")
    .replace(/^\.\//, "")
    .replace(/\/\.\//g, "/")
    .replace(/\/{2,}/g, "/");
}

// Recursively list every regular file under root as { abs, rel (posix), name }.
function walkFiles(root) {
  const files = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) {
        stack.push(full);
      } else if (ent.isFile()) {
        files.push({
          abs: full,
          rel: path.relative(root, full).split(path.sep).join("/"),
          name: ent.name,
        });
      }
    }
  }
  return files;
}

const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;

function evaluateSri(entryId, fileRef, integrity, critical, addSri, distDir) {
  const abs = path.resolve(distDir, fileRef);
  const buf = tryReadCached(abs);
  const m = typeof integrity === "string" ? SRI_RE.exec(integrity) : null;
  if (m && buf !== null) {
    const digest = cachedDigest(m[1], abs, buf);
    if (digest !== m[2]) addSri(entryId, fileRef, "mismatch");
  }
  const strong = m !== null && (m[1] === "sha384" || m[1] === "sha512");
  if (critical && !strong) {
    addSri(entryId, fileRef, "weak_or_missing_sri");
  }
}

function scanPlaylist(plRef, distDir, used, addBroken) {
  const plBuf = tryReadCached(plRef.abs);
  if (plBuf === null) return; // missing playlist file is reported by verifyFileRef
  const content = plBuf.toString("utf8");
  const plDir = path.dirname(plRef.abs);
  for (const rawLine of content.split(/\r\n?|\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    if (/^https?:\/\//i.test(line)) continue; // remote URI
    const segAbs = path.resolve(plDir, line);
    used.add(normalizePosix(path.relative(distDir, segAbs).split(path.sep).join("/")));
    if (tryReadCached(segAbs) === null) addBroken(plRef.entryId, line, "missing_segment");
  }
}

// Enumerate every deduplicated simple directed cycle in the chunks import
// graph. Each cycle is rotated so its lexicographically smallest key leads
// and the start key closes the path.
function findImportCycles(chunks) {
  const memoized = cycleCache.get(chunks);
  if (memoized) return memoized;

  const keys = Object.keys(chunks).sort(lexCmp);
  const keySet = new Set(keys);
  const adjacency = new Map();
  for (const k of keys) {
    const rawImports = chunks[k] && Array.isArray(chunks[k].imports) ? chunks[k].imports : [];
    const deps = [];
    for (const dep of rawImports) {
      const d = String(dep);
      if (keySet.has(d) && !deps.includes(d)) deps.push(d);
    }
    adjacency.set(k, deps.sort(lexCmp));
  }

  const cycleKeys = new Set();
  for (const start of keys) {
    const pathNodes = [start];
    const visited = new Set([start]);
    const dfs = (u) => {
      for (const v of adjacency.get(u) || []) {
        if (v === start) {
          cycleKeys.add(JSON.stringify([...pathNodes, start]));
          continue;
        }
        if (visited.has(v) || v < start) continue; // start must be the min key
        visited.add(v);
        pathNodes.push(v);
        dfs(v);
        pathNodes.pop();
        visited.delete(v);
      }
    };
    dfs(start);
  }

  const cycles = [...cycleKeys].map((s) => JSON.parse(s));
  cycles.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i++) {
      if (a[i] !== b[i]) return lexCmp(a[i], b[i]);
    }
    return a.length - b.length;
  });
  cycleCache.set(chunks, cycles);
  return cycles;
}

/* ------------------------- source map secrets ------------------------ */

const VLQ_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_INDEX = new Map();
for (let i = 0; i < VLQ_ALPHABET.length; i++) VLQ_INDEX.set(VLQ_ALPHABET[i], i);

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  let p = pos;
  while (p < str.length) {
    const digit = VLQ_INDEX.get(str[p]);
    p++;
    if (digit === undefined) break;
    result |= (digit & 0x1f) << shift;
    if (!(digit & 0x20)) break;
    shift += 5;
  }
  const negative = result & 1;
  const magnitude = result >>> 1;
  return { value: negative ? -magnitude : magnitude, next: p };
}

function decodeMappings(mappings) {
  const segments = [];
  if (!mappings) return segments;
  const lines = mappings.split(";");
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
    const line = lines[lineIndex];
    let generatedColumn = 0;
    if (!line) continue;
    for (const segment of line.split(",")) {
      if (!segment) continue;
      let p = 0;
      const fields = [];
      while (p < segment.length) {
        const decoded = decodeVlqAt(segment, p);
        fields.push(decoded.value);
        p = decoded.next;
      }
      if (fields.length === 0) continue;
      generatedColumn += fields[0];
      const seg = { genLine0: lineIndex, genCol0: generatedColumn };
      if (fields.length >= 4) {
        sourceIndex += fields[1];
        originalLine += fields[2];
        originalColumn += fields[3];
        seg.srcIdx = sourceIndex;
        seg.origLine0 = originalLine;
        seg.origCol0 = originalColumn;
      }
      segments.push(seg);
    }
  }
  return segments;
}

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /AKIA[0-9A-Z]{16}/g },
  { kind: "github_token", re: /ghp_[A-Za-z0-9]{20,}/g },
  { kind: "stripe_key", re: /sk_live_[A-Za-z0-9]{16,}/g },
  { kind: "private_key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----/g },
];

function lineNumberOf(content, index) {
  let line = 1;
  for (let i = 0; i < index; i++) {
    if (content.charCodeAt(i) === 10) line++;
  }
  return line;
}

function joinSourceRoot(sourceRoot, source) {
  const src = source == null ? "" : String(source);
  if (!sourceRoot) return src;
  const root = String(sourceRoot);
  if (root.endsWith("/") || root.endsWith("\\")) return root + src.replace(/^\//, "");
  return `${root}/${src}`;
}

function lastSourceMappingUrl(content) {
  const re = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s'"]+)/gi;
  let match;
  let url = null;
  while ((match = re.exec(content)) !== null) url = match[1]; // last one wins
  return url;
}

function parseInlineDataMap(url) {
  const comma = url.indexOf(",");
  if (comma === -1) return null;
  const meta = url.slice(5, comma); // strip leading `data:`
  const payload = url.slice(comma + 1);
  if (/;base64/i.test(meta) || /^base64/i.test(meta)) {
    return Buffer.from(payload, "base64").toString("utf8");
  }
  try {
    return decodeURIComponent(payload);
  } catch {
    return payload;
  }
}

function loadSourceMap(url, genAbs) {
  let text;
  if (url.startsWith("data:")) {
    text = parseInlineDataMap(url);
  } else {
    if (/^https?:\/\//i.test(url)) return null; // remote maps are out of scope
    let rel = url.replace(/#.*$/, "").replace(/\?.*$/, "");
    let mapAbs;
    if (rel.startsWith("file://")) mapAbs = path.resolve(rel.slice(7));
    else if (path.isAbsolute(rel)) mapAbs = rel;
    else mapAbs = path.resolve(path.dirname(genAbs), rel);
    try {
      text = readFileCached(mapAbs).toString("utf8");
    } catch {
      return null;
    }
  }
  if (typeof text !== "string") return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function collectMapFindings(map, genFile, sink) {
  const sections =
    Array.isArray(map.sections) && map.sections.length > 0
      ? map.sections.map((section) => ({
          offLine: (section.offset && section.offset.line) | 0 || 0,
          offCol: (section.offset && section.offset.column) | 0 || 0,
          m: section.map || {},
        }))
      : [{ offLine: 0, offCol: 0, m: map }];

  for (const section of sections) {
    const m = section.m;
    if (!m || !Array.isArray(m.sources)) continue;
    const segments = decodeMappings(m.mappings || "");

    const segmentsBySourceLine = new Map();
    const segmentsWithSource = [];
    for (const seg of segments) {
      if (seg.srcIdx === undefined) continue;
      const key = `${seg.srcIdx}:${seg.origLine0}`;
      let arr = segmentsBySourceLine.get(key);
      if (!arr) {
        arr = [];
        segmentsBySourceLine.set(key, arr);
      }
      arr.push(seg);
      segmentsWithSource.push(seg);
    }

    for (let sourceIndex = 0; sourceIndex < m.sources.length; sourceIndex++) {
      const content = m.sourcesContent ? m.sourcesContent[sourceIndex] : undefined;
      if (typeof content !== "string") continue;
      const origSource = joinSourceRoot(m.sourceRoot, m.sources[sourceIndex]);

      for (const pattern of SECRET_PATTERNS) {
        pattern.re.lastIndex = 0;
        let match;
        while ((match = pattern.re.exec(content)) !== null) {
          const origLine = lineNumberOf(content, match.index);
          const targetLine0 = origLine - 1;
          const candidates = segmentsBySourceLine.get(`${sourceIndex}:${targetLine0}`);

          let chosen = null; // { seg, gc (global 0-based col), gl (global 0-based line) }
          if (candidates && candidates.length > 0) {
            for (const seg of candidates) {
              const gc = section.offCol + seg.genCol0;
              const gl = section.offLine + seg.genLine0;
              if (!chosen || gc < chosen.gc || (gc === chosen.gc && gl < chosen.gl)) {
                chosen = { seg, gc, gl };
              }
            }
          } else {
            // Best-effort fallback: nearest mapped original line for the source.
            let best = null;
            for (const seg of segmentsWithSource) {
              if (seg.srcIdx !== sourceIndex) continue;
              const distance = Math.abs(seg.origLine0 - targetLine0);
              if (!best || distance < best.distance) {
                best = { seg, distance };
              }
            }
            if (best) {
              chosen = {
                seg: best.seg,
                gc: section.offCol + best.seg.genCol0,
                gl: section.offLine + best.seg.genLine0,
              };
            }
          }

          // Coordinates are the mapping segment's generated position (1-based);
          // the secret's own source column is never added to the generated col.
          const genLine = chosen ? chosen.gl + 1 : 1;
          const genCol = chosen ? chosen.gc + 1 : 1;
          sink.add(
            JSON.stringify({
              gen_file: genFile,
              kind: pattern.kind,
              gen_line: genLine,
              gen_col: genCol,
              orig_source: origSource,
              orig_line: origLine,
            })
          );

          if (pattern.re.lastIndex === match.index) pattern.re.lastIndex++;
        }
      }
    }
  }
}

function scanSecretFindings(distDir, jsFiles) {
  const sink = new Set();
  for (const file of jsFiles) {
    let buf;
    try {
      buf = readFileCached(file.abs);
    } catch {
      continue;
    }
    // Fast prefilter before decoding the whole file.
    if (!buf.includes("sourceMappingURL")) continue;
    const url = lastSourceMappingUrl(buf.toString("utf8"));
    if (!url) continue;
    const map = loadSourceMap(url, file.abs);
    if (!map) continue;
    collectMapFindings(map, file.rel, sink);
  }
  const findings = [...sink].map((s) => JSON.parse(s));
  findings.sort((a, b) => {
    return (
      lexCmp(a.gen_file, b.gen_file) ||
      a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col ||
      lexCmp(a.kind, b.kind)
    );
  });
  return findings;
}

function auditDist(distDirInput) {
  const distDir = path.resolve(distDirInput);
  const snapshot = getAuditSnapshot(distDir);
  const { manifest, jsFiles, assetRels, plan } = snapshot;

  const used = new Set();
  const brokenMap = new Map();
  const sriMap = new Map();
  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (!brokenMap.has(key)) brokenMap.set(key, { entry, ref, reason });
  };
  const addSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (!sriMap.has(key)) sriMap.set(key, { entry, file, reason });
  };

  // playerEntry
  verifyFileRef(plan.player, addBroken, addSri, used);

  // chunks (file/SRI checks + missing import keys)
  for (const chunkPlan of plan.chunkPlans) {
    verifyFileRef(chunkPlan.ref, addBroken, addSri, used);
    for (const dep of chunkPlan.imports) {
      if (!plan.chunkKeySet.has(dep)) {
        addBroken(chunkPlan.key, dep, "missing_key");
      }
    }
  }

  // tracks
  for (const track of plan.tracks) verifyFileRef(track.ref, addBroken, addSri, used);

  // playlists (+ their segment references)
  for (const playlist of plan.playlists) {
    verifyFileRef(playlist.ref, addBroken, addSri, used);
    if (playlist.isM3u8) scanPlaylist(playlist.ref, distDir, used, addBroken);
  }

  // orphan assets under assets/
  const orphanAssets = assetRels
    .filter((rel) => !used.has(normalizePosix(rel)))
    .sort(lexCmp);

  const brokenRefs = [...brokenMap.values()].sort((a, b) => {
    return (
      lexCmp(a.entry, b.entry) || lexCmp(a.ref, b.ref) || lexCmp(a.reason, b.reason)
    );
  });

  const sriFailures = [...sriMap.values()].sort((a, b) => {
    return lexCmp(a.entry, b.entry) || lexCmp(a.reason, b.reason);
  });

  const importCycles = findImportCycles(plan.chunks);
  const secretFindings = scanSecretFindings(distDir, jsFiles);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vttshield-bench-"));
  try {
    const parts = ["WEBVTT\n\nSTYLE\n::cue { color: #ffffff; opacity: 0.9; }\n::cue { color: red; background-image: url(javascript:alert(1)); }\n"];
    for (let i = 0; i < 2500; i++) {
      parts.push(
        `00:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}.000 --> 00:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}.800 align:center\n` +
        `<v Host>Line ${i} <b>ok</b><script>x()</script></v>`
      );
    }
    const vttText = parts.join("\n\n");
    const cleaned = cleanVtt(vttText);

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    const nChunks = 450;
    for (let i = 0; i < nChunks; i++) {
      const f = `assets/c${i}.js`;
      const body = `export const id=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`chunk_${i}`] = {
        file: f,
        isCritical: i < 5,
        imports: i < 3 ? [`chunk_${(i + 1) % 3}`] : (i % 5 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    fs.writeFileSync(path.join(dir, "assets/orphan_extra.js"), "console.log(1);\n");
    const entryBody = "export const player=1;\n";
    fs.writeFileSync(path.join(dir, "assets/player.js"), entryBody);
    fs.writeFileSync(
      path.join(dir, "player-manifest.json"),
      JSON.stringify({
        playerEntry: {
          file: "assets/player.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(entryBody).digest("base64"),
        },
        chunks,
        tracks: [],
        playlists: [],
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) {
      audited = auditDist(dir);
    }
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      cues: cleaned.cues,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function main() {
  const [cmd, target] = process.argv.slice(2);
  if (cmd === "clean" && target) {
    console.log(JSON.stringify(cleanVtt(fs.readFileSync(target, "utf8"))));
  } else if (cmd === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    console.error("usage: node vttshield.mjs <clean|audit|bench> [path]");
    process.exit(2);
  }
}

const invokedDirectly =
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (invokedDirectly) {
  try {
    main();
  } catch (err) {
    console.error(`vttshield: ${err && err.message ? err.message : err}`);
    process.exit(1);
  }
}

export {
  cleanVtt,
  auditDist,
  runBench,
  sanitizeStyleBody,
  sanitizeCuePayload,
  findImportCycles,
  decodeCssEscapes,
  clearAuditCaches,
};
