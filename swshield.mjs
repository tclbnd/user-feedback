import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";
import { fileURLToPath } from "node:url";

/* =========================================================================
 * swshield — PWA manifest / service-worker policy hardening + precache audit
 * ========================================================================= */

const CONTROL_WS_RE = /[\x00-\x20\x7f]/;
const CR_NUL_BS_RE = /[\r\n\0\\]/;
const SCHEME_COLON_RE = /[A-Za-z][A-Za-z0-9+.-]{0,31}:/;
const SENSITIVE_MARKERS = [
  "/auth",
  "/login",
  "/oauth",
  "/session",
  "/token",
  "/admin",
  "/api/private",
];
const DANGER_VARY_HEADERS = new Set([
  "x-forwarded-host",
  "x-original-url",
  "x-rewrite-url",
  "x-host",
]);
const WILDCARD_PATTERNS = new Set(["*", "/*", "**", "/**"]);
const DANGER_CONTAINERS = new Set([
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
  "form",
]);
const ORPHAN_EXTS = new Set([".js", ".mjs", ".css", ".json", ".webmanifest"]);
const JS_EXTS = new Set([".js", ".mjs"]);
const SRI_ALGO_BYTES = { sha256: 32, sha384: 48, sha512: 64 };

function cmpString(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function toPosix(p) {
  return String(p).replace(/\\/g, "/");
}

function stripQueryHash(s) {
  const i = s.search(/[?#]/);
  return i === -1 ? s : s.slice(0, i);
}

function hasOwn(obj, key) {
  return obj != null && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key);
}

/* --------------------------- scope / redirect --------------------------- */

function isValidScopeString(s) {
  if (typeof s !== "string" || s.length === 0) return false;
  if (CONTROL_WS_RE.test(s)) return false;
  if (s.includes("\\") || s.includes("//")) return false;
  if (!s.startsWith("/")) return false;
  const canonical = stripQueryHash(s);
  if (canonical.split("/").some((seg) => seg === "..")) return false;
  return true;
}

/**
 * Same-origin scope path rule (README §1):
 *  - original string must be free of CR/LF/NUL, backslash, scheme headers and "//"
 *  - after trimming must start with a single "/"
 *  - no ".." path segments
 *  - canonical path (query/hash stripped) equals scope base or sits under scopePrefix
 */
function isSameScopePath(raw, scopeBase, scopePrefix) {
  if (typeof raw !== "string") return false;
  if (CR_NUL_BS_RE.test(raw)) return false;
  if (raw.includes("//")) return false;
  if (SCHEME_COLON_RE.test(raw)) return false;
  const trimmed = raw.trim();
  if (!trimmed.startsWith("/")) return false;
  const canonical = stripQueryHash(trimmed);
  if (canonical.split("/").some((seg) => seg === "..")) return false;
  return canonical === scopeBase || canonical.startsWith(scopePrefix);
}

function isBlockedIconHost(host) {
  const h = host.toLowerCase();
  if (h === "localhost" || h === "0.0.0.0" || h === "::1") return true;
  if (h.endsWith(".local") || h.endsWith(".internal")) return true;
  if (/^127\./.test(h)) return true;
  if (/^10\./.test(h)) return true;
  if (/^169\.254\./.test(h)) return true;
  if (/^192\.168\./.test(h)) return true;
  if (/^172\.(1[6-9]|2[0-9]|3[01])\./.test(h)) return true;
  if (h.startsWith("fc") || h.startsWith("fd") || h.startsWith("fe80")) return true;
  return false;
}

function iconSrcAllowed(src) {
  if (typeof src !== "string" || src.length === 0) return false;
  if (CONTROL_WS_RE.test(src) || src.includes("\\")) return false;

  const httpsMatch = /^https:\/\/([^/?#]*)([/?#][\s\S]*)?$/i.exec(src);
  if (httpsMatch) {
    const authority = httpsMatch[1];
    if (!authority) return false;
    // Credential-spoofing userinfo segment (user@host) is rejected.
    if (authority.includes("@")) return false;
    let host;
    if (authority.startsWith("[")) {
      const close = authority.indexOf("]");
      if (close === -1) return false;
      host = authority.slice(1, close);
    } else {
      const colon = authority.lastIndexOf(":");
      host = colon === -1 ? authority : authority.slice(0, colon);
    }
    if (!host) return false;
    return !isBlockedIconHost(host);
  }

  // Safe single-slash relative path (anywhere under the published root).
  // '@' inside a path segment (e.g. icon@2x.png) is legitimate.
  if (src.startsWith("/")) {
    if (src.includes("//") || src.includes("..")) return false;
    return true;
  }
  return false;
}

/* ------------------------------- XSS scrub ------------------------------ */

const NAMED_ENTITIES = new Map(
  Object.entries({
    amp: "&", lt: "<", gt: ">", quot: '"', apos: "'",
    nbsp: " ", copy: "©", reg: "®", trade: "™", hellip: "…",
    colon: ":", semicolon: ";", sol: "/", bsol: "\\",
    quest: "?", equals: "=", num: "#", ast: "*",
    lparen: "(", rparen: ")", lbrack: "[", rbrack: "]",
    lbrace: "{", rbrace: "}", comma: ",", period: ".",
    minus: "-", underscore: "_", tilde: "~", circ: "^", bar: "|",
    lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”",
    ndash: "–", mdash: "—", nbsp: " ", thinsp: " ",
  }),
);
const NAMED_ENTITIES_LOWER = new Map(
  [...NAMED_ENTITIES.entries()].map(([k, v]) => [k.toLowerCase(), v]),
);

function codePointToString(cp) {
  try {
    return String.fromCodePoint(cp);
  } catch {
    return "";
  }
}

function decodeEntitiesPass(s) {
  return s
    .replace(/&#x([0-9a-fA-F]+);?/g, (_m, hex) =>
      codePointToString(Number.parseInt(hex, 16)),
    )
    .replace(/&#(\d+);?/g, (_m, dec) =>
      codePointToString(Number.parseInt(dec, 10)),
    )
    .replace(/&([A-Za-z][A-Za-z0-9]+);/g, (m, name) => {
      if (NAMED_ENTITIES.has(name)) return NAMED_ENTITIES.get(name);
      const lower = name.toLowerCase();
      if (NAMED_ENTITIES_LOWER.has(lower)) return NAMED_ENTITIES_LOWER.get(lower);
      return m;
    });
}

/** Repeated HTML entity decoding so double-encoding / numeric obfuscation collapses. */
function deepDecodeEntities(s) {
  let current = s;
  for (let i = 0; i < 8; i += 1) {
    const next = decodeEntitiesPass(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

function tagHasEventHandler(body) {
  // Attribute names are separated by whitespace (and '/' in compact tags such
  // as <img/src/onerror=...>). Scan every attribute-name token.
  const attrNameRe = /(?:^|[\s/])([A-Za-z_:][-A-Za-z0-9_:.]*)/g;
  let m;
  while ((m = attrNameRe.exec(body)) !== null) {
    const name = m[1].toLowerCase();
    if (name.length > 2 && /^on[a-z]+$/.test(name)) return true;
  }
  return false;
}

function tagHasDangerousProtocol(body) {
  const normalized = deepDecodeEntities(body)
    .replace(/[\s\x00-\x1f\x7f]/g, "")
    .toLowerCase();
  return (
    normalized.includes("javascript:") ||
    normalized.includes("vbscript:") ||
    normalized.includes("data:") ||
    normalized.includes("file:") ||
    normalized.includes("//")
  );
}

/**
 * Remove a dangerous element subtree as one block, balancing nested elements
 * of the same name (e.g. <svg><svg…>…</svg></svg>). Returns the new string.
 * Every removed top-level block increments stats.xss exactly once.
 */
function removeDangerContainerBlocks(s, stats) {
  const nameAlt = [...DANGER_CONTAINERS].join("|");
  const openRe = new RegExp(`<(${nameAlt})\\b([^>]*?)>`, "gi");
  let out = "";
  let last = 0;
  let m;
  while ((m = openRe.exec(s)) !== null) {
    const start = m.index;
    const name = m[1].toLowerCase();
    const openTag = m[0];
    out += s.slice(last, start);

    const selfClosing = /\/\s*>$/.test(openTag);
    if (name === "embed" || selfClosing) {
      stats.xss += 1;
      last = openRe.lastIndex;
      continue;
    }

    const tokenRe = new RegExp(`</?${name}\\b[^>]*>`, "gi");
    tokenRe.lastIndex = openRe.lastIndex;
    let depth = 1;
    let end = -1;
    let tok;
    while ((tok = tokenRe.exec(s)) !== null) {
      const token = tok[0];
      if (token.startsWith("</")) {
        depth -= 1;
      } else if (!/\/\s*>$/.test(token)) {
        depth += 1;
      }
      if (depth === 0) {
        end = tokenRe.lastIndex;
        break;
      }
    }

    stats.xss += 1;
    if (end === -1) {
      // Unclosed dangerous container consumes the remainder of the text.
      last = s.length;
      break;
    }
    last = end;
    openRe.lastIndex = end;
  }
  out += s.slice(last);
  return out;
}

/** Clean a manifest display string; stats = { xss }. */
function sanitizeText(input, stats) {
  if (typeof input !== "string") return input;
  let s = input;

  // HTML comments, including the non-standard "--!>" closure, and unclosed comments.
  s = s.replace(/<!--[\s\S]*?(?:--!>|-->)|<!--[\s\S]*$/g, () => {
    stats.xss += 1;
    return "";
  });

  // Processing instructions <? ... ?> (and unclosed variants) are stripped.
  s = s.replace(/<\?[\s\S]*?\?>|<\?[\s\S]*$/g, "");

  // Dangerous containers together with all of their inner text.
  s = removeDangerContainerBlocks(s, stats);

  // Remaining tags: drop event-handler tags and protocol-obfuscated tags.
  s = s.replace(/<\/?[a-zA-Z][^>]*>/g, (tag) => {
    if (tag.startsWith("</")) return tag;
    const body = tag.slice(1, -1);
    if (tagHasEventHandler(body) || tagHasDangerousProtocol(body)) {
      stats.xss += 1;
      return "";
    }
    return tag;
  });

  return s;
}

/* -------------------------------- clean -------------------------------- */

export function cleanConfig(rawInput) {
  const cfg = JSON.parse(JSON.stringify(rawInput == null ? {} : rawInput));
  if (typeof cfg !== "object" || cfg === null || Array.isArray(cfg)) {
    return {
      ok: true,
      config: {},
      scope_violations: [],
      poison_vectors: [],
      blocked_redirect: 0,
      blocked_cache: 0,
      blocked_xss: 0,
    };
  }

  const scopeViolations = new Set();
  const poisonVectors = new Set();
  const blocked = { redirect: 0, cache: 0, xss: 0 };

  // Effective manifest scope (defaults to root when manifest/scope is absent).
  let scopeValue = "/";
  const manifest = cfg.manifest;
  if (manifest && typeof manifest === "object" && !Array.isArray(manifest)) {
    if (hasOwn(manifest, "scope") && manifest.scope !== undefined) {
      if (isValidScopeString(manifest.scope)) {
        scopeValue = manifest.scope;
      } else {
        manifest.scope = "/";
        scopeValue = "/";
        scopeViolations.add("manifest.scope");
        blocked.redirect += 1;
      }
    } else {
      manifest.scope = "/";
      scopeValue = "/";
    }

    const scopeBase = stripQueryHash(scopeValue);
    const scopePrefix = scopeBase.endsWith("/") ? scopeBase : `${scopeBase}/`;

    if (hasOwn(manifest, "start_url")) {
      if (!isSameScopePath(manifest.start_url, scopeBase, scopePrefix)) {
        manifest.start_url = manifest.scope;
        scopeViolations.add("manifest.start_url");
        blocked.redirect += 1;
      }
    }

    for (const field of ["name", "short_name", "description"]) {
      if (typeof manifest[field] === "string") {
        manifest[field] = sanitizeText(manifest[field], blocked);
      }
    }

    if (Array.isArray(manifest.shortcuts)) {
      manifest.shortcuts = manifest.shortcuts.filter((shortcut, i) => {
        if (
          shortcut &&
          typeof shortcut === "object" &&
          !Array.isArray(shortcut) &&
          typeof shortcut.url === "string" &&
          isSameScopePath(shortcut.url, scopeBase, scopePrefix)
        ) {
          if (typeof shortcut.name === "string") {
            shortcut.name = sanitizeText(shortcut.name, blocked);
          }
          if (typeof shortcut.description === "string") {
            shortcut.description = sanitizeText(shortcut.description, blocked);
          }
          return true;
        }
        scopeViolations.add(`shortcuts[${i}].url`);
        blocked.redirect += 1;
        return false;
      });
    }

    const shareTarget = manifest.share_target;
    if (
      shareTarget &&
      typeof shareTarget === "object" &&
      !Array.isArray(shareTarget) &&
      hasOwn(shareTarget, "action")
    ) {
      if (!isSameScopePath(shareTarget.action, scopeBase, scopePrefix)) {
        delete shareTarget.action;
        scopeViolations.add("share_target.action");
        blocked.redirect += 1;
      }
    }

    if (Array.isArray(manifest.icons)) {
      manifest.icons = manifest.icons.filter((icon, i) => {
        if (icon && typeof icon === "object" && !Array.isArray(icon) && iconSrcAllowed(icon.src)) {
          return true;
        }
        scopeViolations.add(`icons[${i}].src`);
        blocked.redirect += 1;
        return false;
      });
    }
  }

  const scopeBase = stripQueryHash(scopeValue);
  const scopePrefix = scopeBase.endsWith("/") ? scopeBase : `${scopeBase}/`;

  if (Array.isArray(cfg.routes)) {
    for (const route of cfg.routes) {
      if (!route || typeof route !== "object" || Array.isArray(route)) continue;

      // Open-redirect / cross-scope redirect targets.
      if (hasOwn(route, "redirectTo")) {
        if (!isSameScopePath(route.redirectTo, scopeBase, scopePrefix)) {
          delete route.redirectTo;
          scopeViolations.add(`route:${route.id}`);
          blocked.redirect += 1;
        }
      }

      // 1. Sensitive authentication/admin paths must never be cached.
      if (typeof route.pattern === "string") {
        const normalizedPattern = route.pattern.toLowerCase().replace(/\/+/g, "/");
        if (
          SENSITIVE_MARKERS.some((marker) => normalizedPattern.includes(marker)) &&
          route.strategy !== "NetworkOnly"
        ) {
          route.strategy = "NetworkOnly";
          poisonVectors.add(`${route.id}:sensitive_cache`);
          blocked.cache += 1;
        }
      }

      // 2. Opaque (cross-origin/no-cors) responses must not be cached.
      if (route.allowOpaque === true && route.strategy !== "NetworkOnly") {
        route.allowOpaque = false;
        poisonVectors.add(`${route.id}:opaque_cache`);
        blocked.cache += 1;
      }

      // 3. Forgeable proxy-forwarding Vary headers are stripped.
      if (Array.isArray(route.varyHeaders)) {
        let removedHeaders = 0;
        route.varyHeaders = route.varyHeaders.filter((header) => {
          if (typeof header === "string" && DANGER_VARY_HEADERS.has(header.toLowerCase())) {
            removedHeaders += 1;
            return false;
          }
          return true;
        });
        if (removedHeaders > 0) {
          blocked.cache += removedHeaders;
          poisonVectors.add(`${route.id}:poison_vary_header`);
        }
      }

      // 4. Cache name must be a plain safe token.
      if (hasOwn(route, "cacheName")) {
        const name = route.cacheName;
        const valid =
          typeof name === "string" &&
          name.length > 0 &&
          !name.includes("..") &&
          !name.includes("/") &&
          !name.includes("\\") &&
          !CONTROL_WS_RE.test(name);
        if (!valid) {
          route.cacheName = `safe-${route.id}`;
          poisonVectors.add(`${route.id}:invalid_cache_name`);
          blocked.cache += 1;
        }
      }

      // 5. TTL clamp / default.
      if (route.strategy !== "NetworkOnly" && hasOwn(route, "maxAgeSeconds")) {
        const ttl = route.maxAgeSeconds;
        if (typeof ttl !== "number" || !Number.isFinite(ttl) || ttl <= 0) {
          route.maxAgeSeconds = 3600;
          poisonVectors.add(`${route.id}:unsafe_ttl`);
          blocked.cache += 1;
        } else if (ttl > 86400) {
          route.maxAgeSeconds = 86400;
          poisonVectors.add(`${route.id}:unsafe_ttl`);
          blocked.cache += 1;
        }
      }

      // 6. Whole-site wildcard CacheFirst is downgraded to NetworkFirst.
      if (
        typeof route.pattern === "string" &&
        WILDCARD_PATTERNS.has(route.pattern.trim()) &&
        route.strategy === "CacheFirst"
      ) {
        route.strategy = "NetworkFirst";
        poisonVectors.add(`${route.id}:wildcard_cache_first`);
        blocked.cache += 1;
      }
    }
  }

  return {
    ok: true,
    config: cfg,
    scope_violations: [...scopeViolations].sort(cmpString),
    poison_vectors: [...poisonVectors].sort(cmpString),
    blocked_redirect: blocked.redirect,
    blocked_cache: blocked.cache,
    blocked_xss: blocked.xss,
  };
}

/* -------------------------------- audit -------------------------------- */

function walkFiles(rootDir, extSet) {
  const found = [];
  if (!fs.existsSync(rootDir)) return found;
  const stack = [rootDir];
  while (stack.length > 0) {
    const dir = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        stack.push(full);
      } else if (entry.isFile()) {
        if (!extSet || extSet.has(path.extname(entry.name).toLowerCase())) {
          found.push(full);
        }
      }
    }
  }
  return found;
}

function readJsonFile(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    return null;
  }
}

function sha256Hex(filePath) {
  const hash = crypto.createHash("sha256");
  hash.update(fs.readFileSync(filePath));
  return hash.digest("hex");
}

function sriDigestMatches(algo, expectedB64, filePath) {
  try {
    const actual = crypto.createHash(algo).update(fs.readFileSync(filePath)).digest("base64");
    return crypto.timingSafeEqual(Buffer.from(actual), Buffer.from(expectedB64));
  } catch {
    return false;
  }
}

const SRI_FULL_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;

function parseLegalSRI(integrity) {
  if (typeof integrity !== "string") return null;
  const m = SRI_FULL_RE.exec(integrity);
  if (!m) return null;
  const algo = m[1];
  const b64 = m[2];
  const expectedBytes = SRI_ALGO_BYTES[algo];
  const decoded = Buffer.from(b64, "base64");
  if (decoded.length !== expectedBytes) return null;
  // Re-encode to make sure the base64 text is canonical/padding-consistent.
  if (decoded.toString("base64") !== b64) return null;
  return { algo, b64 };
}

/* ----------------------------- source maps ----------------------------- */

const VLQ_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_INDEX = new Map([...VLQ_B64].map((ch, i) => [ch, i]));

/** Decode a VLQ base64 sequence into signed integers (negative values supported). */
export function decodeVLQ(segment) {
  const values = [];
  let i = 0;
  while (i < segment.length) {
    let raw = 0;
    let shift = 0;
    let digit;
    do {
      const ch = segment[i++];
      digit = VLQ_INDEX.get(ch);
      if (digit === undefined) return values;
      raw += (digit & 0x1f) * 2 ** shift;
      shift += 5;
    } while (digit & 0x20);
    const magnitude = Math.floor(raw / 2);
    values.push(raw & 1 ? -magnitude : magnitude);
  }
  return values;
}

/** Decode a source-map mappings string into segments with 0-based coordinates. */
function decodeMappings(mappings, offsetLine = 0, offsetColumn = 0) {
  const segments = [];
  if (typeof mappings !== "string" || mappings.length === 0) return segments;
  let genLine = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  for (const line of mappings.split(";")) {
    let genCol = 0;
    if (line.length > 0) {
      for (const segmentText of line.split(",")) {
        if (segmentText.length === 0) continue;
        const v = decodeVLQ(segmentText);
        if (v.length === 0) continue;
        genCol += v[0];
        const seg = { gl: genLine + offsetLine, gc: genCol + offsetColumn };
        if (v.length >= 4) {
          srcIdx += v[1];
          origLine += v[2];
          origCol += v[3];
          seg.si = srcIdx;
          seg.ol = origLine;
          seg.oc = origCol;
          if (v.length >= 5) {
            nameIdx += v[4];
            seg.ni = nameIdx;
          }
        }
        segments.push(seg);
      }
    }
    genLine += 1;
  }
  return segments;
}

function parseDataUriMap(url) {
  const comma = url.indexOf(",");
  if (comma === -1) return null;
  const meta = url.slice(5, comma); // strip leading "data:"
  const payload = url.slice(comma + 1);
  const params = meta.split(";").slice(1);
  const isBase64 = params.some((p) => /^base64$/i.test(p.trim()));
  let jsonText;
  if (isBase64) {
    jsonText = Buffer.from(payload, "base64").toString("utf8");
  } else {
    try {
      jsonText = decodeURIComponent(payload);
    } catch {
      jsonText = payload;
    }
  }
  try {
    return JSON.parse(jsonText);
  } catch {
    return null;
  }
}

function joinSourceRoot(sourceRoot, source) {
  const root = typeof sourceRoot === "string" ? sourceRoot : "";
  const src = String(source);
  if (!root) return src;
  if (/^[a-z][a-z0-9+.-]*:/i.test(src) || src.startsWith("/")) return `${root.replace(/\/+$/, "")}${src}`;
  return root.endsWith("/") ? root + src : `${root}/${src}`;
}

/**
 * Flatten a v3 map or an indexed map (sections) into attribution units.
 * Each unit owns decoded segments (section offsets applied), display source
 * names and original source contents (embedded or resolved from disk).
 */
function buildMapUnits(mapObj, baseDir, fallbackSourceDir) {
  const units = [];

  const visit = (obj, offLine, offCol, unitBaseDir) => {
    if (!obj || typeof obj !== "object") return;
    if (Array.isArray(obj.sections) && obj.sections.length > 0) {
      for (const section of obj.sections) {
        if (!section || typeof section !== "object" || !section.map) continue;
        const offset = section.offset || { line: 0, column: 0 };
        visit(
          section.map,
          offLine + (Number(offset.line) || 0),
          offCol + (Number(offset.column) || 0),
          unitBaseDir,
        );
      }
      return;
    }

    const rawSources = Array.isArray(obj.sources) ? obj.sources : [];
    const rawContents = Array.isArray(obj.sourcesContent) ? obj.sourcesContent : [];
    const sourceRoot = typeof obj.sourceRoot === "string" ? obj.sourceRoot : "";
    const sources = rawSources.map((s) => joinSourceRoot(sourceRoot, s));
    const contents = rawSources.map((rawSrc, i) => {
      const embedded = rawContents[i];
      if (typeof embedded === "string") return embedded;
      try {
        const candidate = path.resolve(unitBaseDir, sourceRoot || "", String(rawSrc));
        if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
          return fs.readFileSync(candidate, "utf8");
        }
      } catch {
        /* fall through */
      }
      if (fallbackSourceDir) {
        try {
          const candidate = path.resolve(fallbackSourceDir, sourceRoot || "", String(rawSrc));
          if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
            return fs.readFileSync(candidate, "utf8");
          }
        } catch {
          /* ignore */
        }
      }
      return null;
    });

    units.push({
      segments: decodeMappings(obj.mappings, offLine, offCol),
      sources,
      contents,
    });
  };

  visit(mapObj, 0, 0, baseDir);
  return units;
}

function lastSourceMappingUrl(text) {
  const re = /\/\/[#@][ \t]*sourceMappingURL=([^\r\n]+)/gi;
  let last = null;
  let m;
  while ((m = re.exec(text)) !== null) {
    last = m[1].trim();
  }
  return last;
}

const SECRET_PATTERNS = [
  ["aws_key", /\b(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])/g],
  ["github_token", /\bgh[pousr]_[A-Za-z0-9]{36,}(?![A-Za-z0-9])/g],
  ["github_token", /\bgithub_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])/g],
  ["stripe_key", /\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}(?![A-Za-z0-9])/g],
  ["private_key", /-----BEGIN (?:[A-Z][A-Z ]*?)?PRIVATE KEY(?: BLOCK)?-----/g],
];

function scanSourceContentForSecrets(content, emit) {
  const lines = content.split(/\r\n|\n|\r/);
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    const line = lines[lineIndex];
    for (const [kind, re] of SECRET_PATTERNS) {
      re.lastIndex = 0;
      let match;
      while ((match = re.exec(line)) !== null) {
        emit(kind, lineIndex);
        if (match.index === re.lastIndex) re.lastIndex += 1; // guard zero-width
      }
    }
  }
}

function collectSecretFindings(distDir) {
  const findings = [];
  const jsFiles = walkFiles(distDir, JS_EXTS).sort(cmpString);

  for (const genFileAbs of jsFiles) {
    let genText;
    try {
      genText = fs.readFileSync(genFileAbs, "utf8");
    } catch {
      continue;
    }
    const mapUrl = lastSourceMappingUrl(genText);
    if (!mapUrl) continue;

    const genRel = toPosix(path.relative(distDir, genFileAbs));
    let units = [];

    if (mapUrl.startsWith("data:")) {
      const mapObj = parseDataUriMap(mapUrl);
      if (mapObj) {
        units = buildMapUnits(mapObj, path.dirname(genFileAbs), path.dirname(genFileAbs));
      }
    } else {
      const cleanUrl = mapUrl.split(/[?#]/)[0];
      let mapAbs = null;
      if (/^file:\/\//i.test(cleanUrl)) {
        try {
          mapAbs = fileURLToPath(new URL(cleanUrl));
        } catch {
          mapAbs = null;
        }
      } else if (/^[a-z][a-z0-9+.-]*:/i.test(cleanUrl)) {
        mapAbs = null; // remote http(s) maps are not part of the offline release
      } else if (cleanUrl.startsWith("/")) {
        mapAbs = path.join(distDir, cleanUrl.replace(/^\/+/, ""));
      } else {
        mapAbs = path.resolve(path.dirname(genFileAbs), cleanUrl);
      }
      if (mapAbs && fs.existsSync(mapAbs)) {
        const mapObj = readJsonFile(mapAbs);
        if (mapObj) {
          units = buildMapUnits(mapObj, path.dirname(mapAbs), path.dirname(genFileAbs));
        }
      }
    }

    for (const unit of units) {
      // For each (source, original line) keep the segment with the smallest
      // generated column (tie -> smallest generated line).
      const bestByLine = new Map();
      for (const seg of unit.segments) {
        if (seg.si === undefined) continue;
        const key = `${seg.si}\u0000${seg.ol}`;
        const current = bestByLine.get(key);
        if (
          !current ||
          seg.gc < current.gc ||
          (seg.gc === current.gc && seg.gl < current.gl)
        ) {
          bestByLine.set(key, seg);
        }
      }

      unit.sources.forEach((origSource, sourceIndex) => {
        const content = unit.contents[sourceIndex];
        if (typeof content !== "string") return;
        scanSourceContentForSecrets(content, (kind, origLine0) => {
          const seg = bestByLine.get(`${sourceIndex}\u0000${origLine0}`);
          const genLine = seg ? seg.gl + 1 : origLine0 + 1;
          const genCol = seg ? seg.gc + 1 : 1;
          findings.push({
            gen_file: genRel,
            gen_line: genLine,
            gen_col: genCol,
            orig_source: origSource,
            orig_line: origLine0 + 1,
            kind,
          });
        });
      });
    }
  }

  const deduped = new Map();
  for (const finding of findings) {
    const key = [finding.gen_file, finding.gen_line, finding.gen_col, finding.kind].join("\u0000");
    if (!deduped.has(key)) deduped.set(key, finding);
  }
  return [...deduped.values()].sort((a, b) => {
    return (
      cmpString(a.gen_file, b.gen_file) ||
      a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col ||
      cmpString(a.kind, b.kind)
    );
  });
}

/* -------------------------------- audit -------------------------------- */

export function auditDist(distArg) {
  const distDir = path.resolve(String(distArg));
  const manifestPath = path.join(distDir, "precache-manifest.json");
  let manifest = {};
  if (fs.existsSync(manifestPath)) {
    const parsed = readJsonFile(manifestPath);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) manifest = parsed;
  }

  const brokenMap = new Map();
  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (!brokenMap.has(key)) brokenMap.set(key, { entry, ref, reason });
  };

  const sriMap = new Map();
  const addSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (!sriMap.has(key)) sriMap.set(key, { entry, file, reason });
  };

  // Referenced asset set (normalized posix paths relative to dist).
  const referenced = new Set();
  const rememberRef = (file) => {
    if (typeof file !== "string" || file.length === 0) return;
    let rel = toPosix(file).replace(/^\.\//, "");
    rel = rel.replace(/^\/+/, "");
    referenced.add(rel);
  };

  if (manifest.swEntry && typeof manifest.swEntry === "object") {
    rememberRef(manifest.swEntry.file);
  }
  if (typeof manifest.webManifest === "string") rememberRef(manifest.webManifest);
  const precache = manifest.precache && typeof manifest.precache === "object" ? manifest.precache : {};
  const runtimeChunks =
    manifest.runtimeChunks && typeof manifest.runtimeChunks === "object" ? manifest.runtimeChunks : {};
  for (const value of Object.values(precache)) if (value && typeof value === "object") rememberRef(value.file);
  for (const value of Object.values(runtimeChunks)) if (value && typeof value === "object") rememberRef(value.file);

  // Orphan assets: recursive scan of assets/ for registered asset types.
  const orphanAssets = walkFiles(path.join(distDir, "assets"), ORPHAN_EXTS)
    .map((abs) => toPosix(path.relative(distDir, abs)))
    .filter((rel) => !referenced.has(rel))
    .sort(cmpString);

  // ---- broken refs: missing files ---------------------------------------
  const checkFileRef = (entry, file) => {
    if (typeof file !== "string" || file.length === 0) return null;
    const abs = path.join(distDir, file);
    if (!fs.existsSync(abs)) {
      addBroken(entry, file, "missing_file");
      return null;
    }
    return abs;
  };

  const swEntryAbs = checkFileRef("swEntry", manifest.swEntry?.file);
  const webManifestAbs = checkFileRef("webManifest", manifest.webManifest);

  const precacheEntries = Object.entries(precache);
  const runtimeEntries = Object.entries(runtimeChunks);

  for (const [key, value] of precacheEntries) checkFileRef(key, value?.file);
  for (const [key, value] of runtimeEntries) checkFileRef(key, value?.file);

  // ---- missing dependency keys + cycle graph -----------------------------
  const graph = new Map();
  const allKeys = new Set([...precacheEntries.map(([k]) => k), ...runtimeEntries.map(([k]) => k)]);

  const collectImports = (key, value) => {
    const deps = new Set();
    if (value && Array.isArray(value.imports)) {
      for (const dep of value.imports) {
        if (typeof dep !== "string") continue;
        deps.add(dep);
        if (!allKeys.has(dep)) addBroken(key, dep, "missing_key");
      }
    }
    graph.set(key, deps);
  };
  for (const [key, value] of precacheEntries) collectImports(key, value);
  for (const [key, value] of runtimeEntries) collectImports(key, value);

  // All distinct simple directed cycles, canonically rotated to the smallest
  // key and closed by repeating that key at the end.
  const cycles = [];
  const cycleKeys = new Set();
  const sortedNodes = [...allKeys].sort(cmpString);
  for (const start of sortedNodes) {
    const stack = [start];
    const onStack = new Set([start]);
    const dfs = (u) => {
      const neighbors = graph.get(u);
      if (!neighbors) return;
      for (const v of neighbors) {
        if (v === start) {
          const cycle = [...stack, start];
          const signature = cycle.join("\u0000");
          if (!cycleKeys.has(signature)) {
            cycleKeys.add(signature);
            cycles.push(cycle);
          }
        } else if (!onStack.has(v) && allKeys.has(v) && cmpString(v, start) >= 0) {
          onStack.add(v);
          stack.push(v);
          dfs(v);
          stack.pop();
          onStack.delete(v);
        }
      }
    };
    dfs(start);
  }
  cycles.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i += 1) {
      const c = cmpString(a[i], b[i]);
      if (c !== 0) return c;
    }
    return a.length - b.length;
  });

  // ---- revision reconciliation for precache entries ---------------------
  for (const [key, value] of precacheEntries) {
    if (!value || typeof value.file !== "string") continue;
    if (typeof value.revision === "string" && value.revision.startsWith("sha256:")) {
      const abs = path.join(distDir, value.file);
      if (fs.existsSync(abs)) {
        const actual = sha256Hex(abs);
        const declared = value.revision.slice("sha256:".length).trim().toLowerCase();
        if (actual !== declared) addBroken(key, value.revision, "revision_mismatch");
      }
    }
  }

  // ---- web manifest icon reconciliation --------------------------------
  if (typeof manifest.webManifest === "string" && webManifestAbs) {
    const webManifestJson = readJsonFile(webManifestAbs);
    if (webManifestJson && Array.isArray(webManifestJson.icons)) {
      const wmDir = path.dirname(webManifestAbs);
      for (const icon of webManifestJson.icons) {
        if (!icon || typeof icon.src !== "string") continue;
        const src = icon.src;
        if (/^[a-z][a-z0-9+.-]*:/i.test(src) || src.startsWith("//")) continue; // remote/data URI
        const relCandidates = [];
        if (src.startsWith("/")) {
          relCandidates.push(path.join(distDir, src.replace(/^\/+/, "")));
        } else {
          relCandidates.push(path.join(distDir, src));
          relCandidates.push(path.resolve(wmDir, src));
        }
        const exists = relCandidates.some((candidate) => {
          try {
            return fs.existsSync(candidate) && fs.statSync(candidate).isFile();
          } catch {
            return false;
          }
        });
        if (!exists) addBroken("webManifest", src, "missing_icon");
      }
    }
  }

  // ---- SRI verification --------------------------------------------------
  const verifyIntegrity = (entry, file, integrity) => {
    if (typeof file !== "string") return;
    const abs = path.join(distDir, file);
    if (!fs.existsSync(abs)) return; // missing_file already reported
    const legal = parseLegalSRI(integrity);
    if (legal) {
      if (!sriDigestMatches(legal.algo, legal.b64, abs)) {
        addSri(entry, file, "mismatch");
      }
    }
  };

  verifyIntegrity("swEntry", manifest.swEntry?.file, manifest.swEntry?.integrity);
  for (const [key, value] of precacheEntries) {
    verifyIntegrity(key, value?.file, value?.integrity);
  }
  for (const [key, value] of runtimeEntries) {
    verifyIntegrity(key, value?.file, value?.integrity);
  }

  const requireStrongSRI = (entry, file, integrity) => {
    if (typeof file !== "string" || file.length === 0) return;
    const legal = parseLegalSRI(integrity);
    if (!legal || (legal.algo !== "sha384" && legal.algo !== "sha512")) {
      addSri(entry, file, "weak_or_missing_sri");
    }
  };

  if (manifest.swEntry && typeof manifest.swEntry === "object" && typeof manifest.swEntry.file === "string") {
    requireStrongSRI("swEntry", manifest.swEntry.file, manifest.swEntry.integrity);
  }
  for (const [key, value] of precacheEntries) {
    requireStrongSRI(key, value?.file, value?.integrity);
  }
  for (const [key, value] of runtimeEntries) {
    if (value && value.isCritical === true) {
      requireStrongSRI(key, value?.file, value?.integrity);
    }
  }

  const brokenRefs = [...brokenMap.values()].sort((a, b) => {
    return cmpString(a.entry, b.entry) || cmpString(a.ref, b.ref) || cmpString(a.reason, b.reason);
  });
  const sriFailures = [...sriMap.values()].sort((a, b) => {
    return cmpString(a.entry, b.entry) || cmpString(a.reason, b.reason);
  });

  // ---- source-map credential forensics ----------------------------------
  const secretFindings = collectSecretFindings(distDir);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: cycles,
    secret_findings: secretFindings,
  };
}

/* -------------------------------- bench -------------------------------- */

export function runBench() {
  const t0 = performance.now();
  const routes = [];
  for (let i = 0; i < 120; i += 1) {
    routes.push({
      id: `r${i}`,
      pattern: i % 5 === 0 ? `/api/private/r${i}` : `/app/data/${i}`,
      strategy: i % 7 === 0 ? "CacheFirst" : "StaleWhileRevalidate",
      cacheName: i % 10 === 0 ? `../bad/${i}` : `app-v${i}`,
      varyHeaders: i % 4 === 0 ? ["Accept", "X-Forwarded-Host"] : ["Accept"],
      allowOpaque: i % 6 === 0,
      maxAgeSeconds: i % 8 === 0 ? 999999 : 1800,
      redirectTo: i % 9 === 0 ? "//evil.test/steal" : `/app/view/${i}`,
    });
  }
  const shortcuts = [];
  for (let i = 0; i < 120; i += 1) {
    shortcuts.push({
      name: `Item ${i} <script>x()</script><!-- c --!>`,
      description: `Desc ${i} <svg><svg onload=alert(1)>leak</svg></svg>`,
      url: i % 3 === 0 ? `/app/../escape/${i}` : `/app/item/${i}`,
    });
  }
  const sample = {
    manifest: {
      name: "Bench PWA <img src=x onerror=alert(1)>",
      short_name: "Bench",
      description: "Safe text ".repeat(300) + "<script>bad()</script>",
      scope: "/app/",
      start_url: "/app/index.html",
      shortcuts,
      icons: [{ src: "/assets/icon.png" }, { src: "https://127.0.0.1/i.png" }],
    },
    routes,
  };
  for (let r = 0; r < 12; r += 1) {
    cleanConfig(sample);
  }

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "swshield-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const precache = {};
    const runtimeChunks = {};
    const swBody = Buffer.from("self.addEventListener('fetch',()=>{});\n");
    fs.writeFileSync(path.join(assets, "sw.js"), swBody);
    for (let i = 0; i < 40; i += 1) {
      const b = Buffer.from(`export const p${i}=${i};\n`);
      const name = `assets/p${i}.js`;
      fs.writeFileSync(path.join(tmp, name), b);
      precache[`p${i}`] = {
        file: name,
        revision: "sha256:" + crypto.createHash("sha256").update(b).digest("hex"),
        isCritical: true,
        imports: i > 0 ? [`p${i - 1}`] : [],
        integrity: "sha384-" + crypto.createHash("sha384").update(b).digest("base64"),
      };
    }
    for (let i = 0; i < 20; i += 1) {
      const b = Buffer.from(`export const r${i}=${i};\n`);
      const name = `assets/r${i}.js`;
      fs.writeFileSync(path.join(tmp, name), b);
      runtimeChunks[`r${i}`] = {
        file: name,
        isCritical: i % 2 === 0,
        imports: ["p0"],
        integrity: "sha384-" + crypto.createHash("sha384").update(b).digest("base64"),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "precache-manifest.json"),
      JSON.stringify({
        swEntry: {
          file: "assets/sw.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(swBody).digest("base64"),
        },
        precache,
        runtimeChunks,
      }),
    );
    for (let k = 0; k < 5; k += 1) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const elapsedSec = (performance.now() - t0) / 1000;
  return { ok: true, elapsed_sec: Number(elapsedSec.toFixed(4)) };
}

/* --------------------------------- CLI --------------------------------- */

const invokedEntry = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (invokedEntry === fileURLToPath(import.meta.url)) {
  const [, , cmd, arg] = process.argv;
  try {
    if (cmd === "clean") {
      const data = JSON.parse(fs.readFileSync(arg, "utf8"));
      process.stdout.write(`${JSON.stringify(cleanConfig(data))}\n`);
    } else if (cmd === "audit") {
      process.stdout.write(`${JSON.stringify(auditDist(arg))}\n`);
    } else if (cmd === "bench") {
      process.stdout.write(`${JSON.stringify(runBench())}\n`);
    } else {
      process.stderr.write("usage: node swshield.mjs <clean|audit|bench> [path]\n");
      process.exit(2);
    }
  } catch (err) {
    process.stderr.write(`${err && err.stack ? err.stack : String(err)}\n`);
    process.exit(1);
  }
}
