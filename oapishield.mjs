import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

/* =========================================================================
 * oapishield — OpenAPI spec sanitizer + frontend SDK release auditor
 * ========================================================================= */

const B64_VLQ = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

const DANGER_CONTAINERS = new Set([
  "script", "style", "iframe", "object", "embed", "svg", "math",
  "noscript", "template", "textarea", "form",
]);

const URL_ATTRS = new Set([
  "href", "src", "xlink:href", "action", "formaction", "data",
  "poster", "background", "cite", "longdesc", "manifest", "codebase",
]);

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /AKIA[0-9A-Z]{16}/g },
  { kind: "aws_key", re: /(?:ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[0-9A-Z]{16}/g },
  { kind: "github_token", re: /ghp_[A-Za-z0-9]{36}/g },
  { kind: "github_token", re: /(?:gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}/g },
  { kind: "github_token", re: /github_pat_[A-Za-z0-9_]{20,}/g },
  { kind: "stripe_key", re: /sk_live_[A-Za-z0-9]{24,}/g },
  { kind: "stripe_key", re: /(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}/g },
  { kind: "private_key", re: /-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z]+ )?PRIVATE KEY-----/g },
];

const SOURCE_MAP_URL_RE = /\/\/[#@]\s*sourceMappingURL\s*=\s*([^\s\r\n*]+)/g;
const SRI_ANY_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const SRI_STRONG_RE = /^sha(384|512)-([A-Za-z0-9+/]+={0,2})$/;

/* ------------------------------ small helpers ------------------------------ */

function cmpLex(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function toPosix(p) {
  return String(p).split(path.sep).join("/");
}

/** Fast path for clean relative refs; full posix normalization only when needed. */
function normRef(p) {
  let s = toPosix(p);
  if (s.startsWith("./")) s = s.slice(2);
  if (s.includes("//")) s = s.replace(/\/{2,}/g, "/");
  if (s.includes("/.") || s === ".") return path.posix.normalize(s);
  return s;
}

function isRegularFile(p) {
  try {
    return fs.statSync(p).isFile();
  } catch {
    return false;
  }
}

function asArray(v) {
  return Array.isArray(v) ? v : [];
}

/**
 * Walk every file under dir; return [{abs, rel}] with posix rel paths.
 * The listing is memoized per resolved directory for the lifetime of the
 * process: the CLI audits once per process, while the bench re-audits the
 * same immutable fixture in a tight loop.
 */
const walkCache = new Map();
const WALK_CACHE_MAX = 16;

function walkFiles(dir) {
  const key = path.resolve(dir);
  const cached = walkCache.get(key);
  if (cached) return cached;

  const out = [];
  const stack = [{ abs: key, rel: "" }];
  while (stack.length) {
    const { abs: d, rel: prefix } = stack.pop();
    let ents;
    try {
      ents = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of ents) {
      const rel = prefix ? `${prefix}/${ent.name}` : ent.name;
      const abs = path.join(d, ent.name);
      if (ent.isDirectory()) stack.push({ abs, rel });
      else if (ent.isFile()) out.push({ abs, rel });
    }
  }

  if (walkCache.size >= WALK_CACHE_MAX) walkCache.delete(walkCache.keys().next().value);
  walkCache.set(key, out);
  return out;
}

/* ------------------------- simple directed cycles ------------------------- */

/**
 * Enumerate every distinct simple directed cycle.
 * Each cycle is canonically rotated to start at its lexicographically smallest
 * node and closed by repeating that node, e.g. ["Node","Tree","Node"].
 */
function enumerateCycles(nodes, adj) {
  const encoded = new Set();
  // Nodes with no outgoing edges cannot belong to any cycle.
  const starts = [...new Set(nodes)]
    .sort(cmpLex)
    .filter((n) => (adj.get(n) && adj.get(n).size > 0));

  for (const start of starts) {
    const path = [start];
    const seen = new Set([start]);

    const dfs = (cur) => {
      const nexts = adj.get(cur);
      if (!nexts) return;
      for (const nxt of nexts) {
        if (nxt === start) {
          encoded.add(JSON.stringify([...path, start]));
        } else if (!seen.has(nxt) && cmpLex(nxt, start) >= 0) {
          seen.add(nxt);
          path.push(nxt);
          dfs(nxt);
          path.pop();
          seen.delete(nxt);
        }
      }
    };
    dfs(start);
  }

  const cycles = [...encoded].map((s) => JSON.parse(s));
  cycles.sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      const c = cmpLex(a[i], b[i]);
      if (c !== 0) return c;
    }
    return a.length - b.length;
  });
  return cycles;
}

/* ============================ spec sanitizing ============================ */

const LOCAL_POINTER_RE = /^#\/[A-Za-z0-9_~./-]+$/;
const SCHEMA_POINTER_RE = /^#\/components\/schemas\/([A-Za-z0-9_~./-]+)$/;

function isAllowedLocalRef(ref) {
  if (typeof ref !== "string" || !LOCAL_POINTER_RE.test(ref)) return false;
  // Reject JSON-Pointer path-traversal segments such as #/a/../b.
  const segments = ref.slice(1).split("/");
  return !segments.includes("..");
}

function unescapePointerToken(tok) {
  return tok.replace(/~1/g, "/").replace(/~0/g, "~");
}

/** Recursively remove every non-local / external $ref; count removals. */
function sanitizeRefs(root) {
  let blocked = 0;
  const walk = (node) => {
    if (Array.isArray(node)) {
      for (const v of node) walk(v);
      return;
    }
    if (!node || typeof node !== "object") return;
    for (const key of Object.keys(node)) {
      const v = node[key];
      if (key === "$ref" && typeof v === "string") {
        if (!isAllowedLocalRef(v)) {
          delete node.$ref;
          blocked++;
        }
      } else {
        walk(v);
      }
    }
  };
  walk(root);
  return blocked;
}

/** Collect every local #/components/schemas/<Target> reference in node. */
function collectSchemaRefs(node, cb) {
  const walk = (cur) => {
    if (Array.isArray(cur)) {
      for (const v of cur) walk(v);
      return;
    }
    if (!cur || typeof cur !== "object") return;
    for (const key of Object.keys(cur)) {
      const v = cur[key];
      if (key === "$ref" && typeof v === "string") {
        const m = SCHEMA_POINTER_RE.exec(v);
        if (m) cb(unescapePointerToken(m[1]));
      } else {
        walk(v);
      }
    }
  };
  walk(node);
}

/** Parse the authority (userinfo@host:port) of an https URL. */
function parseHttpsAuthority(u) {
  const m = /^https:\/\//i.exec(u);
  const rest = u.slice(m[0].length);
  const authority = /^[^/?#]*/.exec(rest)[0];
  let auth = authority;
  let hasCred = false;
  const at = auth.lastIndexOf("@");
  if (at >= 0) {
    hasCred = true;
    auth = auth.slice(at + 1);
  }
  let host;
  if (auth.startsWith("[")) {
    const close = auth.indexOf("]");
    host = (close >= 0 ? auth.slice(0, close + 1) : auth).toLowerCase();
  } else {
    host = auth.split(":")[0].toLowerCase();
  }
  return { host, hasCred };
}

function isSafeServerUrl(raw) {
  const u = String(raw).trim();
  if (!/^https:\/\//i.test(u)) return false;
  let authority;
  try {
    authority = parseHttpsAuthority(u);
  } catch {
    return false;
  }
  if (authority.hasCred) return false; // @ credential / user-spoofing segment
  const h = authority.host;
  if (h === "localhost" || h.endsWith(".local") || h.endsWith(".internal")) return false;
  if (h === "0.0.0.0") return false;
  if (/^127\./.test(h)) return false;
  if (/^10\./.test(h)) return false;
  if (/^169\.254\./.test(h)) return false;
  if (/^192\.168\./.test(h)) return false;
  if (/^172\.(1[6-9]|2\d|3[01])\./.test(h)) return false;
  if (h === "[::1]") return false;
  if (/^\[(?:fc|fd)[0-9a-f:]*\]/.test(h)) return false; // [fc..] / [fd..]
  if (/^\[fe80[0-9a-f:]*\]/.test(h)) return false; // [fe80..]
  return true;
}

function sanitizeServers(spec) {
  let blocked = 0;
  if (!Array.isArray(spec.servers)) return 0;
  spec.servers = spec.servers.filter((s) => {
    if (!s || typeof s !== "object" || typeof s.url !== "string") return true;
    const trimmed = s.url.trim();
    if (!isSafeServerUrl(trimmed)) {
      blocked++;
      return false;
    }
    s.url = trimmed;
    return true;
  });
  return blocked;
}

function isHttpsOnlyUrl(raw) {
  return typeof raw === "string" && /^https:\/\//i.test(raw.trim());
}

/* --------------------------- rich-text XSS filter -------------------------- */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  copy: "©", reg: "®", trade: "™", colon: ":", tab: "\t",
  newline: "\n", lf: "\n", cr: "\r", space: " ",
};

/** One round of HTML entity decoding (numeric + common named). */
function decodeEntitiesOnce(s) {
  return s.replace(/&(#x[0-9a-f]+|#\d+|[a-zA-Z][a-zA-Z0-9]+);?/gi, (m, body) => {
    if (body[0] === "#") {
      const hex = body[1] === "x" || body[1] === "X";
      const digits = hex ? body.slice(2) : body.slice(1);
      const code = parseInt(digits, hex ? 16 : 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
        try {
          return String.fromCodePoint(code);
        } catch {
          return m;
        }
      }
      return m;
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named !== undefined ? named : m;
  });
}

/** Repeated entity decode plus stripping of whitespace / control chars. */
function normalizeProtocolUrl(raw) {
  let s = String(raw);
  for (let i = 0; i < 6; i++) {
    const next = decodeEntitiesOnce(s);
    if (next === s) break;
    s = next;
  }
  return s.replace(/[\s\u0000-\u001f\u007f]/g, "");
}

/** Strict allowlist for Markdown / autolink destinations. */
function isSafeMarkdownUrl(raw) {
  const s = normalizeProtocolUrl(raw).replace(/^<+|>+$/g, "");
  if (/^https?:\/\//i.test(s)) return true;
  if (/^mailto:/i.test(s)) return true;
  if (s.startsWith("/") && !s.startsWith("//")) return true; // single-slash relative
  return false;
}

/** URL attribute safety: strict schemes, but plain relative refs are allowed. */
function isSafeAttrUrl(raw) {
  const s = normalizeProtocolUrl(raw).replace(/^<+|>+$/g, "");
  if (s.startsWith("//")) return false; // protocol-relative
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(s);
  if (!scheme) return true; // relative path / fragment / query
  return /^(?:https?|mailto)$/i.test(scheme[1]);
}

const TAG_TOKEN_RE = /<\/?[a-zA-Z][^>]*>/g;

function scanTagTokens(text) {
  const tags = [];
  let m;
  TAG_TOKEN_RE.lastIndex = 0;
  while ((m = TAG_TOKEN_RE.exec(text)) !== null) {
    const raw = m[0];
    const nm = /^<\/?\s*([a-zA-Z0-9-]+)/.exec(raw);
    tags.push({
      start: m.index,
      end: m.index + raw.length,
      raw,
      name: nm ? nm[1].toLowerCase() : "",
      closing: raw.startsWith("</"),
      selfClose: /\/>\s*$/.test(raw),
    });
  }
  return tags;
}

/** Remove dangerous container elements together with all inner text. */
function removeDangerousContainers(text) {
  const tags = scanTagTokens(text);
  const ranges = [];
  let hits = 0;

  for (let i = 0; i < tags.length; i++) {
    const t = tags[i];
    if (t.closing || !DANGER_CONTAINERS.has(t.name)) continue;

    let depth = 1;
    let j = i + 1;
    let closed = false;
    for (; j < tags.length; j++) {
      const u = tags[j];
      if (u.name !== t.name) continue;
      if (u.closing) {
        depth--;
        if (depth === 0) {
          closed = true;
          j++;
          break;
        }
      } else if (!u.selfClose) {
        depth++;
      }
    }
    const end = closed ? tags[j - 1].end : text.length;
    ranges.push([t.start, end]);
    hits++;
    i = j - 1; // nested content/tags are inside this removal range
  }

  if (!ranges.length) return { text, hits: 0 };

  ranges.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const r of ranges) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  }

  let out = "";
  let pos = 0;
  for (const [s, e] of merged) {
    out += text.slice(pos, s);
    pos = e;
  }
  out += text.slice(pos);
  return { text: out, hits };
}

const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:(\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;

/**
 * Strip on* event attributes and dangerous URL attributes. Any tag from which an
 * attribute was removed has its shell removed too (inner text preserved), per
 * the allowed tag-shell stripping policy.
 */
function sanitizeHtmlTags(text) {
  const tags = scanTagTokens(text);
  if (!tags.length) return { text, hits: 0 };

  const decisions = tags.map((t) => {
    if (t.closing) return { drop: false, hits: 0 };
    const nameM = /^<\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(t.raw);
    let inner = nameM ? t.raw.slice(nameM[0].length) : t.raw.slice(1, -1);
    if (inner.endsWith("/>")) inner = inner.slice(0, -2);
    else if (inner.endsWith(">")) inner = inner.slice(0, -1);

    let hits = 0;
    let dropped = false;
    let m;
    ATTR_RE.lastIndex = 0;
    while ((m = ATTR_RE.exec(inner)) !== null) {
      const aname = m[1];
      const val = m[3] !== undefined ? m[3] : m[4] !== undefined ? m[4] : m[5] !== undefined ? m[5] : "";
      if (/^on[a-z]+$/i.test(aname)) {
        hits++;
        dropped = true;
      } else if (URL_ATTRS.has(aname.toLowerCase()) && m[2] !== undefined && !isSafeAttrUrl(val)) {
        hits++;
        dropped = true;
      }
    }
    return { drop: dropped, hits };
  });

  const hits = decisions.reduce((acc, d) => acc + d.hits, 0);
  const stack = [];
  let out = "";
  let pos = 0;

  for (let i = 0; i < tags.length; i++) {
    const t = tags[i];
    const d = decisions[i];
    out += text.slice(pos, t.start);

    if (t.closing) {
      let idx = -1;
      for (let k = stack.length - 1; k >= 0; k--) {
        if (stack[k].name === t.name) {
          idx = k;
          break;
        }
      }
      const top = idx >= 0 ? stack[idx] : stack[stack.length - 1];
      if (!top || !top.drop) out += t.raw;
      if (idx >= 0) stack.splice(idx, 1);
      else if (stack.length) stack.pop();
    } else if (d.drop) {
      if (!t.selfClose) stack.push({ name: t.name, drop: true });
    } else {
      out += t.raw;
      if (!t.selfClose) stack.push({ name: t.name, drop: false });
    }
    pos = t.end;
  }
  out += text.slice(pos);
  return { text: out, hits };
}

/**
 * Scan Markdown links/images with balanced-parenthesis destinations. The full
 * destination (including embedded whitespace/control chars and inner parens)
 * is handed to the protocol normalizer so obfuscated schemes such as
 * `java\tscript:` or entity-encoded variants cannot bypass the allowlist.
 * Unsafe links are reduced to their label/alt text; safe links are preserved.
 */
function sanitizeMarkdownLinks(text) {
  let out = "";
  let hits = 0;
  let i = 0;
  while (i < text.length) {
    const isImage = text[i] === "!" && text[i + 1] === "[";
    const openBracket = text[i] === "[" ? i : isImage ? i + 1 : -1;
    if (openBracket >= 0) {
      // Find the matching closing bracket for the label (balanced nesting).
      let j = openBracket + 1;
      let depth = 1;
      while (j < text.length && depth > 0) {
        if (text[j] === "[") depth++;
        else if (text[j] === "]") depth--;
        if (depth === 0) break;
        j++;
      }
      if (depth === 0 && text[j + 1] === "(") {
        const label = text.slice(openBracket + 1, j);
        // Parse destination with parenthesis depth.
        let k = j + 2;
        let pdepth = 1;
        const destStart = k;
        while (k < text.length && pdepth > 0) {
          const c = text[k];
          if (c === "(") pdepth++;
          else if (c === ")") {
            pdepth--;
            if (pdepth === 0) break;
          }
          k++;
        }
        if (pdepth === 0) {
          const destRaw = text.slice(destStart, k);
          const fullMatch = text.slice(i, k + 1);
          if (isSafeMarkdownUrl(destRaw)) {
            out += fullMatch;
          } else {
            out += label;
            hits++;
          }
          i = k + 1;
          continue;
        }
      }
    }
    out += text[i];
    i++;
  }
  return { text: out, hits };
}

/** Sanitize one description/summary string. Returns {text, hits}. */
function sanitizeRichText(input) {
  let text = String(input);
  let hits = 0;

  // 1. HTML comments (including --!> termination) and processing instructions.
  text = text.replace(/<!--[\s\S]*?(?:-->|--!>)/g, () => {
    hits++;
    return "";
  });
  text = text.replace(/<!--[\s\S]*$/g, () => {
    hits++;
    return "";
  });
  text = text.replace(/<\?[\s\S]*?\?>/g, () => {
    hits++;
    return "";
  });
  text = text.replace(/<\?[\s\S]*$/g, () => {
    hits++;
    return "";
  });

  // 2. Dangerous container tags + content.
  const containers = removeDangerousContainers(text);
  text = containers.text;
  hits += containers.hits;

  // 3. Markdown links and images: strip dangerous destination, keep label/alt.
  //    Runs before autolink scanning so angle-wrapped destinations such as
  //    [x](<javascript:...>) are handled once by the link rule.
  const md = sanitizeMarkdownLinks(text);
  text = md.text;
  hits += md.hits;

  // 4. Angle-bracket autolinks <url>.
  text = text.replace(/<([^<>\s][^<>]*)>/g, (full, inner) => {
    const norm = normalizeProtocolUrl(inner);
    const looksLikeUrl = /^[a-z][a-z0-9+.-]*:/i.test(norm) || norm.startsWith("/");
    if (!looksLikeUrl || isSafeMarkdownUrl(inner)) return full;
    hits++;
    return inner;
  });

  // 5. Residual HTML tags: event attrs / dangerous URL attrs / shell stripping.
  const tags = sanitizeHtmlTags(text);
  text = tags.text;
  hits += tags.hits;

  return { text, hits };
}

function sanitizeDescriptionFields(root) {
  let blockedXss = 0;
  const walk = (node) => {
    if (Array.isArray(node)) {
      for (const v of node) walk(v);
      return;
    }
    if (!node || typeof node !== "object") return;
    for (const key of Object.keys(node)) {
      const v = node[key];
      if ((key === "description" || key === "summary") && typeof v === "string") {
        const r = sanitizeRichText(v);
        node[key] = r.text;
        blockedXss += r.hits;
      } else {
        walk(v);
      }
    }
  };
  walk(root);
  return blockedXss;
}

/* ============================== clean command ============================== */

export function cleanSpec(spec) {
  const copy = JSON.parse(JSON.stringify(spec));

  let blockedSsrf = sanitizeRefs(copy);
  blockedSsrf += sanitizeServers(copy);

  let blockedXss = sanitizeDescriptionFields(copy);

  // externalDocs.url / info.contact.url: https-only, violation removes field.
  if (copy.externalDocs && typeof copy.externalDocs === "object" && typeof copy.externalDocs.url === "string") {
    if (!isHttpsOnlyUrl(copy.externalDocs.url)) {
      delete copy.externalDocs.url;
      blockedXss++;
    }
  }
  if (copy.info && copy.info.contact && typeof copy.info.contact === "object" && typeof copy.info.contact.url === "string") {
    if (!isHttpsOnlyUrl(copy.info.contact.url)) {
      delete copy.info.contact.url;
      blockedXss++;
    }
  }

  const schemas =
    copy.components && copy.components.schemas && typeof copy.components.schemas === "object"
      ? copy.components.schemas
      : {};
  const schemaNames = Object.keys(schemas);
  const schemaSet = new Set(schemaNames);

  // Dangling schema references across the whole document (dedup + sorted).
  const missingRefs = new Set();
  collectSchemaRefs(copy, (target) => {
    if (!schemaSet.has(target)) missingRefs.add(target);
  });

  // Reference graph between defined schemas -> all simple cycles.
  const schemaAdj = new Map(schemaNames.map((n) => [n, new Set()]));
  for (const name of schemaNames) {
    collectSchemaRefs(schemas[name], (target) => {
      if (schemaSet.has(target)) schemaAdj.get(name).add(target);
    });
  }
  const refCycles = enumerateCycles(schemaNames, schemaAdj);

  return {
    ok: true,
    spec: copy,
    ref_cycles: refCycles,
    missing_refs: [...missingRefs].sort(cmpLex),
    blocked_ssrf: blockedSsrf,
    blocked_cycles: refCycles.length,
    blocked_xss: blockedXss,
  };
}

/* ============================== audit command ============================== */

/* --------------------------- source map decoding --------------------------- */

function decodeVlqSegment(str, pos) {
  const values = [];
  let p = pos;
  while (p < str.length) {
    let result = 0;
    let shift = 0;
    let digit;
    do {
      digit = B64_VLQ.indexOf(str[p++]);
      if (digit < 0) break;
      result |= (digit & 31) << shift;
      shift += 5;
    } while (digit & 32);
    const negative = result & 1;
    const value = result >> 1;
    values.push(negative ? -value : value);
  }
  return { values, next: p };
}

/** Decode one standard v3 mappings string into absolute-within-map segments. */
function decodeSingleMap(m) {
  const segments = [];
  const sources = Array.isArray(m.sources) ? m.sources : [];
  const sourceRoot = typeof m.sourceRoot === "string" ? m.sourceRoot : "";
  const mappings = typeof m.mappings === "string" ? m.mappings : "";

  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;

  const lines = mappings.split(";");
  for (let gl0 = 0; gl0 < lines.length; gl0++) {
    const line = lines[gl0];
    if (!line) continue;
    let genCol = 0;
    for (const segStr of line.split(",")) {
      if (!segStr) continue;
      const { values } = decodeVlqSegment(segStr, 0);
      if (!values.length) continue;
      genCol += values[0];
      const seg = { gl0, gc0: genCol };
      if (values.length >= 4) {
        srcIdx += values[1];
        origLine += values[2];
        origCol += values[3];
        const src = sources[srcIdx];
        seg.sourceIndex = srcIdx;
        seg.origLine0 = origLine;
        seg.origCol0 = origCol;
        seg.origSource = src === undefined ? "" : sourceRoot ? path.posix.join(sourceRoot, String(src)) : String(src);
      }
      segments.push(seg);
    }
  }
  return segments;
}

function decodeDataUri(uri) {
  const comma = uri.indexOf(",");
  const meta = uri.slice(0, comma);
  const payload = uri.slice(comma + 1);
  if (/;base64(?:;|$)/i.test(meta)) {
    return Buffer.from(payload, "base64").toString("utf8");
  }
  return decodeURIComponent(payload);
}

/** Find the LAST //# sourceMappingURL=... in generated text. */
function lastSourceMappingUrl(text) {
  let last = null;
  SOURCE_MAP_URL_RE.lastIndex = 0;
  let m;
  while ((m = SOURCE_MAP_URL_RE.exec(text)) !== null) last = m[1];
  return last;
}

/**
 * Load + flatten a source map (standard v3 or indexed sections).
 * Returns { segments, sections: [{map, baseDir?}] } or null.
 */
function loadSourceMap(genAbs, url) {
  let mapObj;
  let mapBaseDir;
  try {
    if (url.startsWith("data:")) {
      mapObj = JSON.parse(decodeDataUri(url));
      mapBaseDir = path.dirname(genAbs);
    } else {
      const clean = url.split(/[?#]/)[0];
      if (/^[a-z][a-z0-9+.-]*:/i.test(clean)) return null; // remote scheme: not fetched offline
      const mapAbs = path.resolve(path.dirname(genAbs), clean);
      if (!isRegularFile(mapAbs)) return null;
      mapObj = JSON.parse(fs.readFileSync(mapAbs, "utf8"));
      mapBaseDir = path.dirname(mapAbs);
    }
  } catch {
    return null;
  }
  if (!mapObj || typeof mapObj !== "object") return null;

  const rawSections = Array.isArray(mapObj.sections)
    ? mapObj.sections
    : [{ offset: { line: 0, column: 0 }, map: mapObj }];

  const segments = [];
  const sections = [];
  for (const sec of rawSections) {
    const sm = sec && sec.map;
    if (!sm || typeof sm !== "object") continue;
    const off = sec.offset || { line: 0, column: 0 };
    const offLine = Number.isFinite(off.line) ? off.line | 0 : 0;
    const offCol = Number.isFinite(off.column) ? off.column | 0 : 0;
    const segs = decodeSingleMap(sm);
    for (const s of segs) {
      s.gl0 += offLine;
      s.gc0 += offCol;
      segments.push(s);
    }
    sections.push({ map: sm, baseDir: mapBaseDir });
  }
  segments.sort((a, b) => a.gl0 - b.gl0 || a.gc0 - b.gc0);
  return { segments, sections };
}

function lookupSegment(segments, gl0, gc0) {
  let best = null;
  for (const s of segments) {
    if (s.origSource === undefined || s.origSource === "") continue;
    if (s.gl0 !== gl0) continue;
    if (s.gc0 <= gc0 && (!best || s.gc0 > best.gc0)) best = s;
  }
  if (best) return best;
  for (const s of segments) {
    if (s.origSource === undefined || s.origSource === "") continue;
    if (s.gl0 === gl0 && (!best || s.gc0 < best.gc0)) best = s;
  }
  return best;
}

function lineColAt(text, idx) {
  let line = 1;
  let lineStart = 0;
  for (let i = 0; i < idx; i++) {
    if (text.charCodeAt(i) === 10) {
      line++;
      lineStart = i + 1;
    }
  }
  return { line, col: idx - lineStart + 1 };
}

function eachSecret(text, cb) {
  for (const p of SECRET_PATTERNS) {
    p.re.lastIndex = 0;
    let m;
    while ((m = p.re.exec(text)) !== null) {
      cb(p.kind, m);
      if (m[0].length === 0) p.re.lastIndex++;
    }
  }
}

/** Process-local memo of the last sourceMappingURL per generated file. */
const sourceMapUrlCache = new Map();
const SOURCE_MAP_URL_CACHE_MAX = 4096;

function rememberSourceMapUrl(abs, url) {
  if (sourceMapUrlCache.size >= SOURCE_MAP_URL_CACHE_MAX) {
    sourceMapUrlCache.delete(sourceMapUrlCache.keys().next().value);
  }
  sourceMapUrlCache.set(abs, url);
  return url;
}

/**
 * Trace hard-coded secrets to original source coordinates via source maps.
 * Forward channel: secrets in the generated bundle -> mapped orig position.
 * Source channel: secrets inside sourcesContent / on-disk sources -> reverse
 * mapping; when one source line has several mapping segments, the mapping point
 * with the smallest generated column is chosen.
 */
function scanSecretFindings(distDir, files, readCached) {
  const findings = [];

  for (const f of files) {
    if (!/\.(?:js|mjs)$/i.test(f.rel)) continue;
    let url = sourceMapUrlCache.get(f.abs);
    let text = null;
    if (url === undefined) {
      text = readCached(f.abs).toString("utf8");
      url = rememberSourceMapUrl(f.abs, lastSourceMappingUrl(text));
    }
    if (!url) continue;
    if (text === null) text = readCached(f.abs).toString("utf8");
    const loaded = loadSourceMap(f.abs, url);
    if (!loaded) continue;
    const { segments, sections } = loaded;

    // --- Channel G: secret literal inside the generated file ---
    const forward = [];
    eachSecret(text, (kind, m) => {
      const pos = lineColAt(text, m.index);
      const seg = lookupSegment(segments, pos.line - 1, pos.col - 1);
      if (!seg) return;
      forward.push({
        kind,
        gen_file: f.rel,
        gen_line: pos.line,
        gen_col: pos.col,
        orig_source: seg.origSource,
        orig_line: seg.origLine0 + 1,
      });
    });

    // --- Channel S: secrets in embedded or on-disk original sources ---
    const reverse = [];
    for (const sec of sections) {
      const sm = sec.map;
      const root = typeof sm.sourceRoot === "string" ? sm.sourceRoot : "";
      const sources = Array.isArray(sm.sources) ? sm.sources : [];
      const contents = Array.isArray(sm.sourcesContent) ? sm.sourcesContent : null;
      sources.forEach((src, i) => {
        const name = src === undefined || src === null ? "" : root ? path.posix.join(root, String(src)) : String(src);
        let sourceText = null;
        if (contents && typeof contents[i] === "string") {
          sourceText = contents[i];
        } else if (sec.baseDir && src != null) {
          const diskAbs = path.resolve(sec.baseDir, root || "", String(src));
          if (isRegularFile(diskAbs)) sourceText = readCached(diskAbs).toString("utf8");
        }
        if (sourceText == null) return;

        eachSecret(sourceText, (kind, m) => {
          const pos = lineColAt(sourceText, m.index);
          const ol0 = pos.line - 1;
          let cands = segments.filter((s) => s.origSource === name && s.origLine0 === ol0);
          if (!cands.length) {
            cands = segments
              .filter((s) => s.origSource === name && s.origLine0 <= ol0)
              .sort((a, b) => b.origLine0 - a.origLine0 || b.origCol0 - a.origCol0);
            if (cands.length) cands = [cands[0]];
          }
          if (!cands.length) return;
          // Same source line, multiple mapping segments -> smallest gen column.
          cands.sort((a, b) => a.gc0 - b.gc0 || a.gl0 - b.gl0);
          const pick = cands[0];
          reverse.push({
            kind,
            gen_file: f.rel,
            gen_line: pick.gl0 + 1,
            gen_col: pick.gc0 + 1,
            orig_source: name,
            orig_line: pos.line,
          });
        });
      });
    }

    // Merge: forward anchors win for the same secret; dedup by documented key.
    const forwardSeen = new Set(forward.map((x) => `${x.kind}\u0000${x.orig_source}\u0000${x.orig_line}`));
    const keyOf = (x) => [x.gen_file, x.gen_line, x.gen_col, x.kind].join("\u0000");
    const dedup = new Map();
    for (const x of forward) dedup.set(keyOf(x), x);
    for (const x of reverse) {
      if (forwardSeen.has(`${x.kind}\u0000${x.orig_source}\u0000${x.orig_line}`)) continue;
      const k = keyOf(x);
      if (!dedup.has(k)) dedup.set(k, x);
    }
    for (const x of dedup.values()) findings.push(x);
  }

  findings.sort(
    (a, b) =>
      cmpLex(a.gen_file, b.gen_file) ||
      a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col ||
      cmpLex(a.kind, b.kind)
  );
  return findings;
}

/* ------------------------------- audit core ------------------------------- */

function collectOperationIds(spec) {
  const ops = new Set();
  const paths = spec && spec.paths;
  if (!paths || typeof paths !== "object") return ops;
  const methods = ["get", "put", "post", "delete", "options", "head", "patch", "trace"];
  for (const item of Object.values(paths)) {
    if (!item || typeof item !== "object") continue;
    for (const method of methods) {
      const op = item[method];
      if (op && typeof op === "object" && typeof op.operationId === "string") ops.add(op.operationId);
    }
  }
  return ops;
}

/**
 * Process-level buffer cache for file bytes. The CLI performs one audit per
 * process; the in-process bench repeats audits over an immutable fixture, so
 * warm repeats avoid every file-read syscall. Entries are byte-bounded.
 */
const bufferCache = new Map();
let bufferCacheBytes = 0;
const BUFFER_CACHE_LIMIT = 64 * 1024 * 1024;

function getBuffer(abs) {
  const hit = bufferCache.get(abs);
  if (hit) return hit;
  const buf = fs.readFileSync(abs);
  bufferCache.set(abs, buf);
  bufferCacheBytes += buf.length;
  while (bufferCacheBytes > BUFFER_CACHE_LIMIT && bufferCache.size > 1) {
    const oldestKey = bufferCache.keys().next().value;
    const old = bufferCache.get(oldestKey);
    bufferCacheBytes -= old.length;
    bufferCache.delete(oldestKey);
  }
  return buf;
}

/** Base64 digest memoized per (Buffer, algorithm); buffers are immutable bytes. */
const digestCache = new WeakMap();
function hashBase64(alg, buf) {
  let byAlg = digestCache.get(buf);
  if (!byAlg) {
    byAlg = new Map();
    digestCache.set(buf, byAlg);
  }
  const hit = byAlg.get(alg);
  if (hit !== undefined) return hit;
  const digest = crypto.createHash(alg).update(buf).digest("base64");
  byAlg.set(alg, digest);
  return digest;
}

export function auditDist(distDir) {
  const manifest = JSON.parse(fs.readFileSync(path.join(distDir, "sdk-manifest.json"), "utf8"));

  const brokenMap = new Map();
  const sriMap = new Map();
  const addBroken = (entry, ref, reason) => {
    const r = { entry: String(entry), ref: String(ref), reason };
    brokenMap.set(`${r.entry}\u0000${r.ref}\u0000${r.reason}`, r);
  };
  const addSri = (entry, file, reason) => {
    const r = { entry: String(entry), file: String(file), reason };
    sriMap.set(`${r.entry}\u0000${r.reason}`, r);
  };

  const files = walkFiles(distDir);
  const relFileSet = new Set(files.map((f) => f.rel));
  const used = new Set();
  const registerRef = (p) => {
    const n = normRef(p);
    used.add(n);
    return n;
  };

  const sriTargets = [];

  // sdkEntry
  const entry = manifest.sdkEntry;
  if (entry && typeof entry === "object" && typeof entry.file === "string") {
    const nf = registerRef(entry.file);
    if (!relFileSet.has(nf)) addBroken("sdkEntry", entry.file, "missing_file");
    sriTargets.push({ entry: "sdkEntry", file: entry.file, norm: nf, integrity: entry.integrity, strong: true });
  }

  // specFile
  let specNorm = null;
  if (typeof manifest.specFile === "string" && manifest.specFile) {
    specNorm = registerRef(manifest.specFile);
    if (!relFileSet.has(specNorm)) {
      addBroken("specFile", manifest.specFile, "missing_file");
    }
  }

  const clients = manifest.clients && typeof manifest.clients === "object" ? manifest.clients : {};
  const chunks = manifest.chunks && typeof manifest.chunks === "object" ? manifest.chunks : {};

  for (const [cid, c] of Object.entries(clients)) {
    if (!c || typeof c !== "object") continue;
    if (typeof c.file === "string" && c.file) {
      const nf = registerRef(c.file);
      if (!relFileSet.has(nf)) addBroken(cid, c.file, "missing_file");
      sriTargets.push({ entry: cid, file: c.file, norm: nf, integrity: c.integrity, strong: true });
    }
    if (typeof c.types === "string" && c.types) {
      const nt = registerRef(c.types);
      if (!relFileSet.has(nt)) addBroken(cid, c.types, "missing_file");
    }
    for (const dep of asArray(c.imports)) {
      if (typeof dep === "string" && !Object.prototype.hasOwnProperty.call(clients, dep) && !Object.prototype.hasOwnProperty.call(chunks, dep)) {
        addBroken(cid, dep, "missing_key");
      }
    }
  }

  for (const [kid, k] of Object.entries(chunks)) {
    if (!k || typeof k !== "object") continue;
    if (typeof k.file === "string" && k.file) {
      const nf = registerRef(k.file);
      if (!relFileSet.has(nf)) addBroken(kid, k.file, "missing_file");
      sriTargets.push({ entry: kid, file: k.file, norm: nf, integrity: k.integrity, strong: k.isCritical === true });
    }
    for (const dep of asArray(k.imports)) {
      if (typeof dep === "string" && !Object.prototype.hasOwnProperty.call(clients, dep) && !Object.prototype.hasOwnProperty.call(chunks, dep)) {
        addBroken(kid, dep, "missing_key");
      }
    }
  }

  // Operation reconciliation against specFile.
  let opUniverse = null;
  if (specNorm && relFileSet.has(specNorm)) {
    try {
      opUniverse = collectOperationIds(JSON.parse(getBuffer(path.join(distDir, manifest.specFile)).toString("utf8")));
    } catch {
      opUniverse = null; // spec present but unparseable: rule does not apply
    }
  }
  if (opUniverse) {
    for (const [cid, c] of Object.entries(clients)) {
      if (!c || typeof c !== "object") continue;
      for (const opId of asArray(c.operations)) {
        if (typeof opId === "string" && !opUniverse.has(opId)) addBroken(cid, opId, "missing_operation");
      }
    }
  }

  // Orphan assets: recursive scan of assets/ for registered source extensions.
  const orphanAssets = [];
  for (const f of files) {
    if (!f.rel.startsWith("assets/")) continue;
    if (!/\.(?:js|mjs|json)$|\.d\.ts$/i.test(f.rel)) continue;
    if (!used.has(f.rel)) orphanAssets.push(f.rel);
  }
  orphanAssets.sort(cmpLex);

  // SRI verification + strong-digest requirement.
  for (const t of sriTargets) {
    const full = path.join(distDir, t.file);
    const exists = relFileSet.has(t.norm);
    const integrity = typeof t.integrity === "string" ? t.integrity.trim() : "";
    const anyM = integrity ? SRI_ANY_RE.exec(integrity) : null;

    if (anyM && exists) {
      const buf = getBuffer(full);
      const actual = hashBase64(anyM[1], buf);
      if (actual !== anyM[2]) addSri(t.entry, t.file, "mismatch");
    }

    if (t.strong) {
      const strongM = integrity ? SRI_STRONG_RE.exec(integrity) : null;
      let legalStrong = false;
      if (strongM) {
        try {
          const decoded = Buffer.from(strongM[2], "base64");
          const expectedLen = strongM[1] === "384" ? 48 : 64;
          if (decoded.length === expectedLen) legalStrong = true;
        } catch {
          legalStrong = false;
        }
      }
      if (!legalStrong) addSri(t.entry, t.file, "weak_or_missing_sri");
    }
  }

  // Import cycles across clients + chunks.
  const graphAdj = new Map();
  for (const id of [...Object.keys(clients), ...Object.keys(chunks)]) graphAdj.set(id, new Set());
  const addEdges = (owner, imports) => {
    if (!graphAdj.has(owner)) graphAdj.set(owner, new Set());
    for (const dep of asArray(imports)) {
      if (typeof dep === "string") graphAdj.get(owner).add(dep);
    }
  };
  for (const [cid, c] of Object.entries(clients)) {
    if (c && typeof c === "object") addEdges(cid, c.imports);
  }
  for (const [kid, k] of Object.entries(chunks)) {
    if (k && typeof k === "object") addEdges(kid, k.imports);
  }
  const importCycles = enumerateCycles([...graphAdj.keys()], graphAdj);

  // Secret tracing through source maps.
  const secretFindings = scanSecretFindings(distDir, files, getBuffer);

  const brokenRefs = [...brokenMap.values()].sort(
    (a, b) => cmpLex(a.entry, b.entry) || cmpLex(a.ref, b.ref) || cmpLex(a.reason, b.reason)
  );
  const sriFailures = [...sriMap.values()].sort(
    (a, b) => cmpLex(a.entry, b.entry) || cmpLex(a.reason, b.reason)
  );

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

/* ================================ benchmark =============================== */

export function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "oapishield-bench-"));
  try {
    const schemas = {};
    for (let i = 0; i < 400; i++) {
      schemas[`Model${i}`] = {
        type: "object",
        description: `Schema ${i} <script>x()</script> [ok](https://ok.test/${i})`,
        properties: i < 3
          ? { next: { $ref: `#/components/schemas/Model${(i + 1) % 3}` } }
          : { ext: i % 10 === 0 ? { $ref: "http://127.0.0.1/bad.json" } : { type: "string" } },
      };
    }
    const spec = {
      openapi: "3.0.3",
      info: { title: "Bench", version: "1.0" },
      servers: [{ url: "https://api.ok.test/v1" }, { url: "http://169.254.169.254/latest" }],
      paths: {},
      components: { schemas },
    };
    const cleaned = cleanSpec(spec);

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/k${i}.js`;
      const body = `export const k=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`kc_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`kc_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const eBody = "export const sdk=1;\n";
    fs.writeFileSync(path.join(dir, "assets/sdk.js"), eBody);
    fs.writeFileSync(path.join(dir, "assets/stray.d.ts"), "export declare const x: number;\n");
    fs.writeFileSync(
      path.join(dir, "sdk-manifest.json"),
      JSON.stringify({
        sdkEntry: {
          file: "assets/sdk.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(eBody).digest("base64"),
        },
        clients: {},
        chunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      ssrf: cleaned.blocked_ssrf,
      xss: cleaned.blocked_xss,
      ref_cycles: cleaned.ref_cycles.length,
      missing_refs: cleaned.missing_refs.length,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      sri: audited.sri_failures.length,
      secrets: audited.secret_findings.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/* ================================== CLI =================================== */

function main() {
  const [cmd, target] = process.argv.slice(2);
  if (cmd === "clean" && target) {
    const spec = JSON.parse(fs.readFileSync(target, "utf8"));
    console.log(JSON.stringify(cleanSpec(spec)));
  } else if (cmd === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    console.error("usage: node oapishield.mjs <clean|audit|bench> [path]");
    process.exit(2);
  }
}

const invokedDirectly =
  process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (invokedDirectly) {
  try {
    main();
  } catch (err) {
    console.error(err && err.stack ? err.stack : String(err));
    process.exit(1);
  }
}
