import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";
import { fileURLToPath } from "node:url";

/* ------------------------------------------------------------------ */
/* Constants                                                           */
/* ------------------------------------------------------------------ */

const SAFE_SANDBOX_TOKENS = new Set([
  "allow-scripts",
  "allow-same-origin",
  "allow-forms",
  "allow-popups",
  "allow-downloads",
  "allow-modals",
  "allow-top-navigation-by-user-activation",
]);

const FORBIDDEN_SANDBOX_TOKENS = new Set([
  "allow-top-navigation",
  "allow-popups-to-escape-sandbox",
]);

const SENSITIVE_FEATURES = new Set([
  "camera",
  "microphone",
  "geolocation",
  "usb",
  "serial",
  "hid",
  "payment",
  "publickey-credentials-get",
  "display-capture",
]);

const CONTAINER_TAGS = new Set([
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
  "base",
  "meta",
]);

const ORPHAN_EXTS = new Set([".js", ".mjs", ".css", ".json"]);
const JS_EXTS = new Set([".js", ".mjs"]);
const STRONG_SRI_ALGOS = new Set(["sha384", "sha512"]);
const SRI_ALGO_LENGTH = { sha256: 32, sha384: 48, sha512: 64 };

const DANGER_PROTO_PREFIXES = [
  "javascript:",
  "vbscript:",
  "data:",
  "file:",
  "blob:",
  "//",
];

const SECRET_RULES = [
  { kind: "aws_key", re: /\b(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])/g },
  { kind: "github_token", re: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}(?![A-Za-z0-9])/g },
  { kind: "github_token", re: /\bgithub_pat_[A-Za-z0-9_]{20,}/g },
  { kind: "stripe_key", re: /\bsk_live_[A-Za-z0-9]{20,}(?![A-Za-z0-9])/g },
  { kind: "private_key", re: /-----BEGIN (?:[A-Z][A-Z0-9 ]*?)?PRIVATE KEY-----/g },
];

const B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_INDEX = new Map();
for (let i = 0; i < B64_ALPHABET.length; i += 1) B64_INDEX.set(B64_ALPHABET[i], i);

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

function cmpStrings(a, b) {
  if (a === b) return 0;
  return a < b ? -1 : 1;
}

function toPosix(p) {
  return String(p).split(path.sep).join("/");
}

function stripMatchingQuotes(tok) {
  if (tok.length >= 2) {
    const q = tok[0];
    if ((q === '"' || q === "'") && tok[tok.length - 1] === q) {
      return tok.slice(1, -1);
    }
  }
  return tok;
}

function posixJoin(a, b) {
  const head = typeof a === "string" && a.length > 0 ? a.replace(/\/+$/, "") : "";
  return head ? `${head}/${b}` : String(b);
}

function readUtf8Maybe(fp) {
  try {
    return fs.readFileSync(fp, "utf8");
  } catch {
    return null;
  }
}

function readBufferMaybe(fp) {
  try {
    return fs.readFileSync(fp);
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------ */
/* Strict public-origin validation                                     */
/* ------------------------------------------------------------------ */

function hostBlocked(host) {
  const h = String(host || "").toLowerCase();
  if (h.length === 0) return false;
  if (h.includes("*")) return true;
  if (h === "localhost" || h.endsWith(".local") || h.endsWith(".internal")) return true;
  if (h === "0.0.0.0") return true;
  if (h.startsWith("127.")) return true;
  if (h.startsWith("10.")) return true;
  if (h.startsWith("169.254.")) return true;
  if (h.startsWith("192.168.")) return true;
  if (/^172\.(?:1[6-9]|2[0-9]|3[01])\./.test(h)) return true;
  return false;
}

/** Blocked IPv6 literals: loopback, ULA (fc00::/7) and link-local fe80::/10. */
function ipv6Blocked(literal) {
  const h = String(literal || "").toLowerCase().split("%")[0];
  if (h === "::1" || /^0(?::0){6}:1$/.test(h)) return true;
  if (h.startsWith("fc") || h.startsWith("fd")) return true;
  if (h.startsWith("fe80")) return true;
  return false;
}

/**
 * Validate an authority component (host[:port] or [ipv6][:port]) against the
 * internal / loopback / wildcard block list.
 */
function authorityAllowed(auth) {
  if (typeof auth !== "string" || auth.length === 0) return false;
  if (/\s/.test(auth) || auth.includes("@")) return false;

  if (auth[0] === "[") {
    const close = auth.indexOf("]");
    if (close < 0) return false;
    const host = auth.slice(1, close);
    const tail = auth.slice(close + 1);
    if (tail !== "" && !/^:\d+$/.test(tail)) return false;
    if (ipv6Blocked(host)) return false;
    if (hostBlocked(host)) return false;
    return true;
  }

  const colon = auth.indexOf(":");
  if (colon >= 0) {
    const host = auth.slice(0, colon);
    const port = auth.slice(colon + 1);
    if (port !== "" && !/^\d+$/.test(port)) {
      // Not a host:port authority; it may be an unbracketed IPv6 literal.
      return !ipv6Blocked(auth);
    }
    if (hostBlocked(host)) return false;
    if (ipv6Blocked(auth)) return false;
    return true;
  }

  return !hostBlocked(auth);
}

/**
 * Strict public Origin rule: trimmed value must match
 * ^https://([^/?#@\s]+)$ and the host must not be internal/loopback/wildcard.
 * Returns the normalized (trimmed) origin or null.
 */
export function strictPublicOrigin(value) {
  if (typeof value !== "string") return null;
  const s = value.trim();
  if (!/^https:\/\/[^/?#@\s]+$/.test(s)) return null;
  const auth = s.slice("https://".length);
  return authorityAllowed(auth) ? s : null;
}

/**
 * Iframe src allow-list: either a root-relative single-slash path without
 * "..", backslash, "//" or control characters, or a safe public https URL
 * whose host passes the origin rules and which carries no "@" credential
 * segment.
 */
export function safeIframeSrc(value) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (/[\x00-\x1f\x7f]/.test(value) || /\s/.test(value)) return false;

  if (value.startsWith("/") && value[1] !== "/") {
    return !value.includes("..") && !value.includes("\\") && !value.includes("//");
  }

  if (/^https:\/\//i.test(value)) {
    const rest = value.slice("https://".length);
    const authMatch = /^([^/?#]*)/.exec(rest);
    const auth = authMatch ? authMatch[1] : "";
    if (!auth || auth.includes("@")) return false;
    return authorityAllowed(auth);
  }

  return false;
}

/* ------------------------------------------------------------------ */
/* srcdoc sanitizer: single-pass linear scanner                        */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: " ",
  copy: "©",
  reg: "®",
  trade: "™",
  hellip: "…",
  mdash: "—",
  ndash: "–",
  lsquo: "‘",
  rsquo: "’",
  ldquo: "“",
  rdquo: "”",
  colon: ":",
  sol: "/",
  frasl: "⁄",
  plusmn: "±",
  times: "×",
  divide: "÷",
  deg: "°",
  micro: "µ",
  para: "¶",
  middot: "·",
  bull: "•",
  rarrov: "→",
  larr: "←",
  uarr: "↑",
  darr: "↓",
  laquo: "«",
  raquo: "»",
  cent: "¢",
  pound: "£",
  yen: "¥",
  euro: "€",
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);?/g, (whole, body) => {
    if (body[0] === "#") {
      const hex = body[1] === "x" || body[1] === "X";
      const code = parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
        try {
          return String.fromCodePoint(code);
        } catch {
          return whole;
        }
      }
      return whole;
    }
    if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, body)) {
      return NAMED_ENTITIES[body];
    }
    return whole;
  });
}

/** Repeated entity decoding so nested encodings (e.g. &amp;#106;) unfold. */
function decodeEntitiesMulti(s) {
  let cur = String(s);
  for (let round = 0; round < 8; round += 1) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/**
 * Decode entities over multiple rounds, strip whitespace / control chars and
 * lowercase, then match dangerous protocol prefixes.
 */
function normalizedProtocolText(rawValue) {
  return decodeEntitiesMulti(rawValue)
    .replace(/[\s\x00-\x1f\x7f-\x9f]/g, "")
    .toLowerCase();
}

function hasDangerProtocol(rawValue) {
  if (typeof rawValue !== "string" || rawValue.length === 0) return false;
  const norm = normalizedProtocolText(rawValue);
  for (const prefix of DANGER_PROTO_PREFIXES) {
    if (norm.startsWith(prefix)) return true;
  }
  return false;
}

/** Find the end of an HTML comment; accepts both "-->" and non-standard "--!>". */
function findCommentEnd(html, from) {
  const re = /--(?:!?)>/g;
  re.lastIndex = from;
  const m = re.exec(html);
  return m ? m.index + m[0].length : -1;
}

/** Parse a tag starting at html[i] === "<". Returns null when not a tag. */
function parseTagAt(html, i) {
  const n = html.length;
  let j = i + 1;
  let closing = false;
  if (html[j] === "/") {
    closing = true;
    j += 1;
  }
  const nameStart = j;
  while (j < n && /[A-Za-z0-9-]/.test(html[j])) j += 1;
  if (j === nameStart) return null;
  const name = html.slice(nameStart, j);

  let k = j;
  let quote = null;
  while (k < n) {
    const c = html[k];
    if (quote !== null) {
      if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === ">") {
      break;
    }
    k += 1;
  }
  const hasClose = k < n;
  const end = hasClose ? k + 1 : n;
  const attrText = html.slice(j, hasClose ? k : n);
  return {
    name,
    closing,
    raw: html.slice(i, end),
    end,
    attrText,
    selfClosing: /\/\s*$/.test(attrText),
  };
}

const ATTR_RE = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;

/** A non-container tag is malicious when it carries on* or a danger protocol. */
function tagIsMalicious(tag) {
  if (tag.closing) return false;
  ATTR_RE.lastIndex = 0;
  let m;
  while ((m = ATTR_RE.exec(tag.attrText)) !== null) {
    const attrName = m[1];
    if (/^on/i.test(attrName)) return true;
    const value = m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : m[4];
    if (value !== undefined && hasDangerProtocol(value)) return true;
  }
  return false;
}

function nameAt(html, idx, name, closing) {
  const prefix = closing ? `</${name}` : `<${name}`;
  if (!html.startsWith(prefix, idx)) return false;
  const after = idx + prefix.length;
  const c = html[after];
  return c === undefined || /[\s/>]/.test(c);
}

/**
 * Return the index just after the closing tag of the container element that
 * opens at `tag`. Balances nested same-name elements (raw-text elements such
 * as script/style close at the first matching end tag, per HTML rules).
 */
function findContainerEnd(html, tag) {
  const n = html.length;
  const name = tag.name.toLowerCase();
  const rawText = name === "script" || name === "style";

  if (rawText) {
    const re = new RegExp(`</${name}(?=[\\s>])`, "gi");
    re.lastIndex = tag.end;
    const m = re.exec(html);
    if (!m) return n;
    const gt = html.indexOf(">", m.index);
    return gt === -1 ? n : gt + 1;
  }

  let depth = 1;
  let pos = tag.end;
  while (pos < n) {
    const lt = html.indexOf("<", pos);
    if (lt === -1) return n;
    if (nameAt(html, lt, name, true)) {
      const gt = html.indexOf(">", lt);
      const end = gt === -1 ? n : gt + 1;
      depth -= 1;
      if (depth === 0) return end;
      pos = end;
    } else if (nameAt(html, lt, name, false)) {
      const nested = parseTagAt(html, lt);
      pos = nested ? nested.end : lt + 1;
      if (nested && !nested.closing && !nested.selfClosing) depth += 1;
    } else {
      pos = lt + 1;
    }
  }
  return n;
}

/**
 * Single-pass linear srcdoc scanner. Returns the cleaned document and the
 * number of intercepted constructs (comments, PIs, container blocks and
 * malicious tags each count once).
 */
function scanSrcdocOnce(input) {
  const html = input === null || input === undefined ? "" : String(input);
  const n = html.length;
  let out = "";
  let i = 0;
  let blocked = 0;

  while (i < n) {
    if (html[i] === "<") {
      // HTML comment, including the non-standard "--!>" closer.
      if (html.startsWith("<!--", i)) {
        const end = findCommentEnd(html, i + 4);
        i = end === -1 ? n : end;
        blocked += 1;
        continue;
      }
      // Processing instruction <? ... ?>
      if (html[i + 1] === "?") {
        const end = html.indexOf("?>", i + 2);
        i = end === -1 ? n : end + 2;
        blocked += 1;
        continue;
      }
      const tag = parseTagAt(html, i);
      if (tag) {
        // A well-formed tag contains no extra '<'; a nested '<' signals a
        // mutation / tag-splitting smuggling attempt -> drop the whole token.
        if (tag.raw.indexOf("<", 1) !== -1) {
          i = tag.end;
          blocked += 1;
          continue;
        }
        const lowerName = tag.name.toLowerCase();
        if (CONTAINER_TAGS.has(lowerName)) {
          i = findContainerEnd(html, tag);
          blocked += 1;
          continue;
        }
        if (tagIsMalicious(tag)) {
          i = tag.end;
          blocked += 1;
          continue;
        }
        out += tag.raw;
        i = tag.end;
        continue;
      }
    }
    out += html[i];
    i += 1;
  }

  return { html: out, blocked };
}

/**
 * Sanitize a srcdoc document with the linear scanner run to a fixed point so
 * that nested / mutation-style smuggling cannot leave a dangerous construct
 * behind. Every construct is counted exactly once.
 */
export function sanitizeSrcdoc(input) {
  let html = input === null || input === undefined ? "" : String(input);
  let blocked = 0;
  for (let pass = 0; pass < 8; pass += 1) {
    const result = scanSrcdocOnce(html);
    blocked += result.blocked;
    if (result.html === html) break;
    html = result.html;
  }
  return { html, blocked };
}

/* ------------------------------------------------------------------ */
/* clean <sandbox.json>                                                */
/* ------------------------------------------------------------------ */

function normalizeSandboxTokens(rawList) {
  const seen = new Set();
  const tokens = [];
  for (const raw of rawList) {
    const t = String(raw).trim().toLowerCase();
    if (!t || seen.has(t)) continue;
    seen.add(t);
    tokens.push(t);
  }
  return tokens;
}

/**
 * Process one iframe `allow` entry such as "camera *" or
 * "clipboard-read 'self'". Returns the (possibly rewritten) entry.
 */
function sanitizeAllowEntry(entry, fId, violations, counters) {
  if (typeof entry !== "string") return entry;
  const headMatch = /^\s*([^\s]+)([\s\S]*)$/.exec(entry);
  const feature = headMatch ? headMatch[1].trim().toLowerCase() : entry.trim().toLowerCase();
  if (!SENSITIVE_FEATURES.has(feature)) return entry;

  const rest = headMatch ? headMatch[2].trim() : "";
  const tokens = rest.length > 0 ? rest.split(/\s+/) : [];
  let unsafe = tokens.length === 0;
  for (const rawTok of tokens) {
    const unquoted = stripMatchingQuotes(rawTok).toLowerCase();
    if (rawTok === "*" || unquoted === "*") {
      unsafe = true;
      break;
    }
    if (unquoted === "none" || unquoted === "self") continue;
    // Any explicit origin or unknown delegation token is forbidden.
    unsafe = true;
    break;
  }

  if (unsafe) {
    counters.blockedEscape += 1;
    violations.push(`${fId}:sensitive_feature_delegation`);
    return `${feature} 'none'`;
  }
  return entry;
}

export function cleanConfig(raw) {
  const cfg = JSON.parse(JSON.stringify(raw || {}));
  const violations = [];
  const counters = { blockedEscape: 0, blockedOrigin: 0, blockedXss: 0 };

  if (Array.isArray(cfg.iframes)) {
    for (const f of cfg.iframes) {
      if (!f || typeof f !== "object") continue;
      const fId = f.id;

      // --- sandbox token allow-list / escape combinations ----------
      if (Array.isArray(f.sandbox)) {
        const tokens = normalizeSandboxTokens(f.sandbox);
        const kept = [];
        let hadUnsafeToken = false;
        for (const t of tokens) {
          if (FORBIDDEN_SANDBOX_TOKENS.has(t) || !SAFE_SANDBOX_TOKENS.has(t)) {
            counters.blockedEscape += 1;
            hadUnsafeToken = true;
          } else {
            kept.push(t);
          }
        }
        if (hadUnsafeToken) violations.push(`${fId}:unsafe_sandbox_token`);

        if (kept.includes("allow-scripts") && kept.includes("allow-same-origin")) {
          const idx = kept.indexOf("allow-same-origin");
          kept.splice(idx, 1);
          counters.blockedEscape += 1;
          violations.push(`${fId}:scripts_same_origin_escape`);
        }
        f.sandbox = kept;
      }

      // --- Permissions-Policy allow attribute entries ---------------
      if (Array.isArray(f.allow)) {
        f.allow = f.allow.map((entry) =>
          sanitizeAllowEntry(entry, fId, violations, counters),
        );
      }

      // --- iframe src ------------------------------------------------
      if (typeof f.src === "string" && !safeIframeSrc(f.src)) {
        delete f.src;
        counters.blockedOrigin += 1;
        violations.push(`${fId}:unsafe_src`);
      }

      // --- srcdoc ----------------------------------------------------
      if (typeof f.srcdoc === "string") {
        const result = sanitizeSrcdoc(f.srcdoc);
        f.srcdoc = result.html;
        counters.blockedXss += result.blocked;
      }
    }
  }

  // --- cross-window message routes -----------------------------------
  if (Array.isArray(cfg.messageRoutes)) {
    for (const r of cfg.messageRoutes) {
      if (!r || typeof r !== "object") continue;
      const rId = r.id;

      if (strictPublicOrigin(r.targetOrigin) === null) {
        r.targetOrigin = cfg.hostOrigin;
        counters.blockedOrigin += 1;
        violations.push(`route:${rId}:unsafe_target_origin`);
      } else {
        r.targetOrigin = strictPublicOrigin(r.targetOrigin);
      }

      if (Array.isArray(r.allowedOrigins)) {
        const keptOrigins = [];
        let dropped = 0;
        for (const o of r.allowedOrigins) {
          const normalized = strictPublicOrigin(o);
          if (normalized === null) {
            dropped += 1;
          } else {
            keptOrigins.push(normalized);
          }
        }
        if (dropped > 0) {
          counters.blockedOrigin += dropped;
          violations.push(`route:${rId}:unsafe_allowed_origin`);
        }
        r.allowedOrigins = keptOrigins;
      }

      if (r.allowWildcard === true) {
        r.allowWildcard = false;
        counters.blockedOrigin += 1;
        violations.push(`route:${rId}:wildcard_enabled`);
      }
    }
  }

  // --- global permissions policy -------------------------------------
  if (cfg.permissionsPolicy && typeof cfg.permissionsPolicy === "object" && !Array.isArray(cfg.permissionsPolicy)) {
    const policy = cfg.permissionsPolicy;
    for (const feature of SENSITIVE_FEATURES) {
      const values = policy[feature];
      if (!Array.isArray(values)) continue;
      const kept = [];
      let removed = 0;
      for (const v of values) {
        if (typeof v !== "string") {
          removed += 1;
          continue;
        }
        const t = v.trim();
        const keyword = stripMatchingQuotes(t).toLowerCase();
        if (t === "'none'" || t === "'self'" || keyword === "none" || keyword === "self") {
          kept.push(t);
          continue;
        }
        if (strictPublicOrigin(t) !== null) {
          kept.push(strictPublicOrigin(t));
          continue;
        }
        removed += 1;
      }
      if (removed > 0) {
        counters.blockedEscape += removed;
        violations.push(`policy:${feature}`);
      }
      policy[feature] = kept.length > 0 ? kept : ["'none'"];
    }
  }

  return {
    ok: true,
    config: cfg,
    sandbox_violations: [...new Set(violations)].sort(cmpStrings),
    blocked_escape: counters.blockedEscape,
    blocked_origin: counters.blockedOrigin,
    blocked_xss: counters.blockedXss,
  };
}

/* ------------------------------------------------------------------ */
/* audit <dist_dir>                                                    */
/* ------------------------------------------------------------------ */

function walkFiles(dir) {
  const out = [];
  const stack = [dir];
  while (stack.length > 0) {
    const current = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const full = path.join(current, ent.name);
      if (ent.isDirectory()) {
        stack.push(full);
      } else if (ent.isFile()) {
        out.push(full);
      }
    }
  }
  return out;
}

function hasOwnKey(obj, key) {
  return obj !== null && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key);
}

function parseSri(integrity) {
  if (typeof integrity !== "string") return null;
  const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(integrity.trim());
  if (!m) return null;
  const algo = m[1];
  const b64 = m[2];
  let buf;
  try {
    buf = Buffer.from(b64, "base64");
  } catch {
    return null;
  }
  if (buf.length !== SRI_ALGO_LENGTH[algo]) return null;
  if (buf.toString("base64") !== b64) return null;
  return { algo, b64 };
}

/** Enumerate every distinct simple directed cycle, canonicalized by min key. */
export function enumerateCycles(graph) {
  const nodes = [...graph.keys()].sort(cmpStrings);
  const cycles = [];
  const seen = new Set();

  for (const start of nodes) {
    const pathNodes = [start];
    const onPath = new Set([start]);

    const dfs = (node) => {
      const neighbors = [...(graph.get(node) || [])].sort(cmpStrings);
      for (const next of neighbors) {
        if (next === start) {
          const cycle = [...pathNodes, start];
          const key = cycle.join("\u0001");
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cycle);
          }
        } else if (!onPath.has(next) && cmpStrings(next, start) >= 0) {
          onPath.add(next);
          pathNodes.push(next);
          dfs(next);
          pathNodes.pop();
          onPath.delete(next);
        }
      }
    };

    dfs(start);
  }

  cycles.sort((a, b) => {
    const len = Math.max(a.length, b.length);
    for (let i = 0; i < len; i += 1) {
      const c = cmpStrings(a[i] ?? "", b[i] ?? "");
      if (c !== 0) return c;
    }
    return a.length - b.length;
  });
  return cycles;
}

/* ------------------------- source maps ----------------------------- */

function lastSourceMappingURL(jsText) {
  const re = /\/\/#\s*sourceMappingURL\s*=\s*(\S+)/g;
  let last = null;
  let m;
  while ((m = re.exec(jsText)) !== null) last = m[1];
  return last;
}

function parseDataMap(url) {
  const comma = url.indexOf(",");
  if (comma < 0) return null;
  const meta = url.slice("data:".length, comma);
  const data = url.slice(comma + 1);
  try {
    if (/;base64(?:;|$)/i.test(meta) || /^base64(?:;|$)/i.test(meta)) {
      return JSON.parse(Buffer.from(data, "base64").toString("utf8").replace(/^﻿/, ""));
    }
    return JSON.parse(decodeURIComponent(data));
  } catch {
    return null;
  }
}

function decodeVlqAt(str, start) {
  let result = 0;
  let shift = 0;
  let p = start;
  while (p < str.length) {
    const ch = str[p];
    p += 1;
    const digit = B64_INDEX.get(ch);
    if (digit === undefined) break;
    const continuation = digit & 32;
    const data = digit & 31;
    result += data * 2 ** shift;
    shift += 5;
    if (continuation === 0) break;
  }
  const negative = (result & 1) === 1;
  const magnitude = result >> 1;
  return { value: negative ? -magnitude : magnitude, next: p };
}

/**
 * Decode a source-map v3 mappings string into absolute segment records.
 * Section offsets (index maps) are added to generated coordinates.
 */
export function decodeMappings(mappings, offsetLine = 0, offsetColumn = 0) {
  const segments = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;

  const lines = String(mappings || "").split(";");
  for (let lineIdx = 0; lineIdx < lines.length; lineIdx += 1) {
    const line = lines[lineIdx];
    if (line.length === 0) continue;
    let generatedColumn = 0;
    const parts = line.split(",");
    for (const part of parts) {
      if (part.length === 0) continue;
      const values = [];
      let p = 0;
      while (p < part.length) {
        const decoded = decodeVlqAt(part, p);
        values.push(decoded.value);
        p = decoded.next;
      }
      if (values.length === 0) continue;

      generatedColumn += values[0];
      let segSource = sourceIndex;
      let segOrigLine = originalLine;
      let segOrigCol = originalColumn;

      if (values.length >= 4) {
        sourceIndex += values[1];
        originalLine += values[2];
        originalColumn += values[3];
        segSource = sourceIndex;
        segOrigLine = originalLine;
        segOrigCol = originalColumn;
        // values[4] (name index delta) is intentionally not needed.
      } else if (values.length === 2) {
        sourceIndex += values[1];
        segSource = sourceIndex;
      }

      segments.push({
        genLine0: offsetLine + lineIdx,
        genCol0: offsetColumn + generatedColumn,
        srcIdx: segSource,
        origLine0: segOrigLine,
        origCol0: segOrigCol,
      });
    }
  }
  return segments;
}

function buildMapUnit(map, baseDir, offsetLine, offsetColumn) {
  return {
    segments: decodeMappings(map.mappings, offsetLine, offsetColumn),
    sources: Array.isArray(map.sources) ? map.sources : [],
    sourcesContent: Array.isArray(map.sourcesContent) ? map.sourcesContent : null,
    sourceRoot: typeof map.sourceRoot === "string" ? map.sourceRoot : "",
    baseDir,
  };
}

function loadMapUnits(url, jsFull) {
  let mapJson = null;
  let baseDir = path.dirname(jsFull);

  if (url.startsWith("data:")) {
    mapJson = parseDataMap(url);
  } else {
    const mapRelative = url.split(/[?#]/)[0];
    const mapFull = path.resolve(path.dirname(jsFull), mapRelative);
    baseDir = path.dirname(mapFull);
    const text = readUtf8Maybe(mapFull);
    if (text === null) return [];
    try {
      mapJson = JSON.parse(text.replace(/^﻿/, ""));
    } catch {
      return [];
    }
  }

  if (!mapJson || typeof mapJson !== "object") return [];

  if (Array.isArray(mapJson.sections)) {
    const units = [];
    for (const section of mapJson.sections) {
      if (!section || typeof section !== "object" || !section.map) continue;
      const offset = section.offset || {};
      units.push(
        buildMapUnit(
          section.map,
          baseDir,
          typeof offset.line === "number" ? offset.line : 0,
          typeof offset.column === "number" ? offset.column : 0,
        ),
      );
    }
    return units;
  }

  return [buildMapUnit(mapJson, baseDir, 0, 0)];
}

function sourceTextOf(unit, sourceIndex) {
  const embedded = unit.sourcesContent ? unit.sourcesContent[sourceIndex] : null;
  if (typeof embedded === "string") return embedded;
  const sourceName = unit.sources[sourceIndex];
  if (typeof sourceName !== "string") return null;
  const fp = path.resolve(unit.baseDir, unit.sourceRoot || "", sourceName);
  return readUtf8Maybe(fp);
}

function lineIndexAt(text, index) {
  let line = 0;
  const limit = Math.min(index, text.length);
  for (let i = 0; i < limit; i += 1) {
    if (text.charCodeAt(i) === 10) line += 1;
  }
  return line;
}

function columnIndexAtLineStart(text, index) {
  let lineStart = 0;
  const limit = Math.min(index, text.length);
  for (let i = 0; i < limit; i += 1) {
    if (text.charCodeAt(i) === 10) lineStart = i + 1;
  }
  return index - lineStart;
}

/**
 * Reverse-map an original source line to a generated mapping point. When a
 * source line has several segments, the one with the smallest generated
 * column is used (tie-break: smallest generated line).
 */
function pickMappingPoint(segments, sourceIndex, origLine0) {
  let candidates = segments.filter(
    (s) => s.srcIdx === sourceIndex && s.origLine0 === origLine0,
  );
  if (candidates.length === 0) {
    let nearestLine = -1;
    for (const s of segments) {
      if (s.srcIdx === sourceIndex && s.origLine0 <= origLine0) {
        nearestLine = Math.max(nearestLine, s.origLine0);
      }
    }
    if (nearestLine >= 0) {
      candidates = segments.filter(
        (s) => s.srcIdx === sourceIndex && s.origLine0 === nearestLine,
      );
    }
  }
  if (candidates.length === 0) return null;
  candidates.sort((a, b) => a.genCol0 - b.genCol0 || a.genLine0 - b.genLine0);
  return candidates[0];
}

export function scanSecretFindings(distDir) {
  const findings = [];
  const dedupe = new Set();

  for (const full of walkFiles(distDir)) {
    const ext = path.extname(full).toLowerCase();
    if (!JS_EXTS.has(ext)) continue;
    const jsText = readUtf8Maybe(full);
    if (jsText === null) continue;

    const mappingURL = lastSourceMappingURL(jsText);
    if (!mappingURL) continue;

    const genFile = toPosix(path.relative(distDir, full));
    const units = loadMapUnits(mappingURL, full);

    for (const unit of units) {
      for (let sourceIndex = 0; sourceIndex < unit.sources.length; sourceIndex += 1) {
        const sourceName = unit.sources[sourceIndex];
        if (typeof sourceName !== "string") continue;
        // orig_source is the source identifier recorded in the map; sourceRoot
        // is only used when resolving the original file on disk.
        const origSource = sourceName;
        const sourceText = sourceTextOf(unit, sourceIndex);
        if (typeof sourceText !== "string") continue;

        for (const rule of SECRET_RULES) {
          rule.re.lastIndex = 0;
          let match;
          while ((match = rule.re.exec(sourceText)) !== null) {
            const origLine0 = lineIndexAt(sourceText, match.index);
            const point = pickMappingPoint(unit.segments, sourceIndex, origLine0);
            const genLine = point ? point.genLine0 + 1 : origLine0 + 1;
            const genCol = point
              ? point.genCol0 + 1
              : columnIndexAtLineStart(sourceText, match.index) + 1;

            const finding = {
              gen_file: genFile,
              gen_line: genLine,
              gen_col: genCol,
              kind: rule.kind,
              orig_source: origSource,
              orig_line: origLine0 + 1,
            };
            const key = JSON.stringify(finding);
            if (!dedupe.has(key)) {
              dedupe.add(key);
              findings.push(finding);
            }
          }
        }
      }
    }
  }

  findings.sort((a, b) =>
    cmpStrings(a.gen_file, b.gen_file) ||
    a.gen_line - b.gen_line ||
    a.gen_col - b.gen_col ||
    cmpStrings(a.kind, b.kind),
  );
  return findings;
}

export function auditDist(distDir) {
  const root = path.resolve(distDir);

  let manifest = {};
  const manifestPath = path.join(root, "microapp-manifest.json");
  const manifestText = readUtf8Maybe(manifestPath);
  if (manifestText !== null) {
    try {
      const parsed = JSON.parse(manifestText);
      if (parsed && typeof parsed === "object") manifest = parsed;
    } catch {
      manifest = {};
    }
  }

  const apps = manifest.apps && typeof manifest.apps === "object" ? manifest.apps : {};
  const shared = manifest.shared && typeof manifest.shared === "object" ? manifest.shared : {};

  /* ---------------- orphan assets (recursive) ---------------------- */
  const referenced = new Set();
  const addReferenced = (ref) => {
    if (typeof ref === "string" && ref.length > 0) {
      referenced.add(toPosix(ref).replace(/^\.\//, ""));
    }
  };
  if (manifest.shellEntry && typeof manifest.shellEntry === "object") {
    addReferenced(manifest.shellEntry.file);
  }
  for (const app of Object.values(apps)) {
    if (!app || typeof app !== "object") continue;
    addReferenced(app.entry);
    if (Array.isArray(app.styles)) {
      for (const style of app.styles) addReferenced(style);
    }
  }
  for (const dep of Object.values(shared)) {
    if (dep && typeof dep === "object") addReferenced(dep.file);
  }

  const orphanAssets = [];
  const assetsDir = path.join(root, "assets");
  if (fs.existsSync(assetsDir)) {
    for (const full of walkFiles(assetsDir)) {
      const ext = path.extname(full).toLowerCase();
      if (!ORPHAN_EXTS.has(ext)) continue;
      const rel = toPosix(path.relative(root, full));
      if (!referenced.has(rel)) orphanAssets.push(rel);
    }
  }
  orphanAssets.sort(cmpStrings);

  /* ---------------- broken references ------------------------------ */
  const brokenMap = new Map();
  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (!brokenMap.has(key)) brokenMap.set(key, { entry, ref, reason });
  };
  const regularFileExists = (ref) => {
    try {
      return fs.statSync(path.join(root, ref)).isFile();
    } catch {
      return false;
    }
  };

  const shellEntry = manifest.shellEntry;
  if (shellEntry && typeof shellEntry === "object" && typeof shellEntry.file === "string") {
    if (!regularFileExists(shellEntry.file)) {
      addBroken("shellEntry", shellEntry.file, "missing_file");
    }
  }

  for (const [appId, app] of Object.entries(apps)) {
    if (!app || typeof app !== "object") continue;
    if (typeof app.entry === "string" && !regularFileExists(app.entry)) {
      addBroken(appId, app.entry, "missing_file");
    }
    if (Array.isArray(app.styles)) {
      for (const style of app.styles) {
        if (typeof style === "string" && !regularFileExists(style)) {
          addBroken(appId, style, "missing_file");
        }
      }
    }
    if (Array.isArray(app.sharedDeps)) {
      for (const depKey of app.sharedDeps) {
        if (
          typeof depKey === "string" &&
          !hasOwnKey(apps, depKey) &&
          !hasOwnKey(shared, depKey)
        ) {
          addBroken(appId, depKey, "missing_key");
        }
      }
    }
    if (Array.isArray(manifest.mountPoints) && typeof app.containerSelector === "string") {
      if (!manifest.mountPoints.includes(app.containerSelector)) {
        addBroken(appId, app.containerSelector, "invalid_mount");
      }
    }
  }

  for (const [depKey, dep] of Object.entries(shared)) {
    if (!dep || typeof dep !== "object") continue;
    if (typeof dep.file === "string" && !regularFileExists(dep.file)) {
      addBroken(depKey, dep.file, "missing_file");
    }
    if (Array.isArray(dep.imports)) {
      for (const impKey of dep.imports) {
        if (
          typeof impKey === "string" &&
          !hasOwnKey(apps, impKey) &&
          !hasOwnKey(shared, impKey)
        ) {
          addBroken(depKey, impKey, "missing_key");
        }
      }
    }
  }

  const brokenRefs = [...brokenMap.values()].sort((a, b) =>
    cmpStrings(a.entry, b.entry) || cmpStrings(a.ref, b.ref) || cmpStrings(a.reason, b.reason),
  );

  /* ---------------- SRI --------------------------------------------- */
  const sriMap = new Map();
  const addSriFailure = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (!sriMap.has(key)) sriMap.set(key, { entry, file, reason });
  };

  const checkSri = (entry, file, integrity, requireStrong) => {
    if (typeof file !== "string") return;
    const buffer = readBufferMaybe(path.join(root, file));
    if (buffer === null) return; // missing files are reported as broken_refs
    const parsed = parseSri(integrity);
    if (parsed !== null) {
      const digest = crypto.createHash(parsed.algo).update(buffer).digest("base64");
      if (digest !== parsed.b64) addSriFailure(entry, file, "mismatch");
    }
    if (requireStrong && (parsed === null || !STRONG_SRI_ALGOS.has(parsed.algo))) {
      addSriFailure(entry, file, "weak_or_missing_sri");
    }
  };

  if (shellEntry && typeof shellEntry === "object") {
    checkSri("shellEntry", shellEntry.file, shellEntry.integrity, true);
  }
  for (const [appId, app] of Object.entries(apps)) {
    if (app && typeof app === "object") {
      checkSri(appId, app.entry, app.integrity, true);
    }
  }
  for (const [depKey, dep] of Object.entries(shared)) {
    if (dep && typeof dep === "object") {
      checkSri(depKey, dep.file, dep.integrity, dep.isCritical === true);
    }
  }

  const sriFailures = [...sriMap.values()].sort((a, b) =>
    cmpStrings(a.entry, b.entry) || cmpStrings(a.reason, b.reason),
  );

  /* ---------------- import cycles ----------------------------------- */
  const graph = new Map();
  for (const key of Object.keys(apps)) graph.set(key, new Set());
  for (const key of Object.keys(shared)) {
    if (!graph.has(key)) graph.set(key, new Set());
  }
  for (const [appId, app] of Object.entries(apps)) {
    if (app && typeof app === "object" && Array.isArray(app.sharedDeps)) {
      for (const depKey of app.sharedDeps) {
        if (typeof depKey === "string" && graph.has(depKey)) graph.get(appId).add(depKey);
      }
    }
  }
  for (const [depKey, dep] of Object.entries(shared)) {
    if (dep && typeof dep === "object" && Array.isArray(dep.imports)) {
      for (const impKey of dep.imports) {
        if (typeof impKey === "string" && graph.has(impKey)) graph.get(depKey).add(impKey);
      }
    }
  }
  const importCycles = enumerateCycles(graph);

  /* ---------------- secret findings in source maps ----------------- */
  const secretFindings = scanSecretFindings(root);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

/* ------------------------------------------------------------------ */
/* Benchmark                                                           */
/* ------------------------------------------------------------------ */

function runBench() {
  const t0 = performance.now();
  const iframes = [];
  for (let i = 0; i < 120; i++) {
    iframes.push({
      id: `f${i}`,
      src: i % 5 === 0 ? "https://127.0.0.1/embed" : `/embed/app${i}`,
      srcdoc: `<p>App ${i}</p>` + (i % 4 === 0 ? "<svg><svg onload=alert(1)>leak</svg></svg><!-- c --!>" : ""),
      sandbox: i % 3 === 0 ? ["allow-scripts", "allow-same-origin", "allow-top-navigation"] : ["allow-scripts"],
      allow: i % 6 === 0 ? ["camera *", "clipboard-read 'self'"] : ["clipboard-read 'self'"],
    });
  }
  const messageRoutes = [];
  for (let i = 0; i < 120; i++) {
    messageRoutes.push({
      id: `m${i}`,
      targetOrigin: i % 5 === 0 ? "*" : "https://partner.public.test",
      allowedOrigins: ["https://partner.public.test", ...(i % 7 === 0 ? ["http://bad.test"] : [])],
      allowWildcard: i % 9 === 0,
    });
  }
  const sample = {
    hostOrigin: "https://host.public.test",
    iframes,
    messageRoutes,
    permissionsPolicy: { camera: ["*"], geolocation: ["'self'", "https://10.0.0.1"] },
  };
  for (let r = 0; r < 10; r++) cleanConfig(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "cspbox-bench-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sh = Buffer.from("export const shell=1;\n");
    fs.writeFileSync(path.join(assets, "shell.js"), sh);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    const apps = {};
    const shared = {};
    for (let i = 0; i < 30; i++) {
      const b = Buffer.from(`export const s${i}=${i};\n`);
      const rel = `assets/s${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      shared[`s${i}`] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? [`s${i - 1}`] : [], integrity: sri(b) };
    }
    for (let i = 0; i < 20; i++) {
      const b = Buffer.from(`export const a${i}=${i};\n`);
      const rel = `assets/a${i}.js`;
      fs.writeFileSync(path.join(tmp, rel), b);
      apps[`app${i}`] = {
        entry: rel,
        styles: [],
        containerSelector: "#root",
        sharedDeps: ["s0"],
        integrity: sri(b),
      };
    }
    fs.writeFileSync(
      path.join(tmp, "microapp-manifest.json"),
      JSON.stringify({
        shellEntry: { file: "assets/shell.js", integrity: sri(sh) },
        mountPoints: ["#root"],
        apps,
        shared,
      }),
    );
    for (let k = 0; k < 5; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  console.log(JSON.stringify({ ok: true, elapsed_sec: Number(dt.toFixed(4)) }));
}

/* ------------------------------------------------------------------ */
/* CLI entry (only when executed directly)                             */
/* ------------------------------------------------------------------ */

const invokedScript = process.argv[1] ? path.resolve(process.argv[1]) : "";
const thisModule = fileURLToPath(import.meta.url);
let isDirectInvocation = invokedScript === thisModule;
if (!isDirectInvocation && invokedScript) {
  try {
    isDirectInvocation = fs.realpathSync(invokedScript) === fs.realpathSync(thisModule);
  } catch {
    isDirectInvocation = false;
  }
}

if (isDirectInvocation) {
  const [, , cmd, arg] = process.argv;
  if (cmd === "clean") {
    const rawText = fs.readFileSync(arg, "utf8").replace(/^﻿/, "");
    const raw = JSON.parse(rawText);
    console.log(JSON.stringify(cleanConfig(raw)));
  } else if (cmd === "audit") {
    console.log(JSON.stringify(auditDist(arg)));
  } else if (cmd === "bench") {
    runBench();
  } else {
    console.error("usage: node cspbox.mjs <clean|audit|bench> [path]");
    process.exit(2);
  }
}
