#!/usr/bin/env node
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

/* ------------------------------------------------------------------ */
/* Shared helpers: entity decoding, control-char stripping, URL guard  */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", slash: "/", tab: "\t", newline: "\n",
  equals: "=", semi: ";", hash: "#",
};
const ENTITY_RE = /&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g;

function decodeEntitiesOnce(input) {
  return input.replace(ENTITY_RE, (m, body) => {
    if (body[0] === "#") {
      let cp;
      if (body[1] === "x" || body[1] === "X") {
        cp = parseInt(body.slice(2), 16);
      } else {
        cp = parseInt(body.slice(1), 10);
      }
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return m;
      try {
        return String.fromCodePoint(cp);
      } catch {
        return m;
      }
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named !== undefined ? named : m;
  });
}

// Loop entity decoding (capped), then strip ASCII control chars and
// whitespace (including U+2028/U+2029 which act as line terminators).
function cleanUrlText(raw) {
  let s = String(raw == null ? "" : raw);
  for (let i = 0; i < 10; i++) {
    const next = decodeEntitiesOnce(s);
    if (next === s) break;
    s = next;
  }
  return s.replace(/[\u0000-\u0020\u007f-\u009f\u00a0\u2028\u2029\ufeff]/g, "");
}

function parseIpv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const parts = [m[1], m[2], m[3], m[4]].map((p) => {
    if (p.length > 1 && p[0] === "0") return NaN; // reject leading-zero octals
    return Number(p);
  });
  if (parts.some((p) => !Number.isInteger(p) || p > 255)) return null;
  return parts;
}

// Returns true when the host resolves to loopback / private / link-local /
// cloud metadata / unspecified space.
function isInternalHost(rawHost) {
  if (!rawHost) return true;
  let host = rawHost.toLowerCase();
  if (host.endsWith(".")) host = host.slice(0, -1);
  if (host[0] === "[" && host.endsWith("]")) host = host.slice(1, -1);
  if (!host) return true;

  if (host === "localhost" || host.endsWith(".localhost")) return true;

  // Malformed dotted-quad (octal leading-zero or hex octets) is rejected
  // instead of being silently treated as an opaque DNS name.
  if (/^(?:\d{1,3}|0x[0-9a-fA-F]{1,2})(?:\.(?:\d{1,3}|0x[0-9a-fA-F]{1,2})){3}$/.test(host) &&
      /(^|\.)(0\d+|0x[0-9a-fA-F]+)/.test(host)) {
    return true;
  }

  const v4 = parseIpv4(host);
  if (v4) {
    const [a, b] = v4;
    if (a === 0 || a === 10 || a === 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 192 && b === 168) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    return false;
  }
  // Bare integer literal like http://2130706433/
  if (/^\d+$/.test(host)) {
    const n = Number(host);
    if (Number.isInteger(n) && n >= 0 && n <= 0xffffffff) {
      const a = Math.floor(n / 16777216) % 256;
      const b = Math.floor(n / 65536) % 256;
      const c = Math.floor(n / 256) % 256;
      const d = n % 256;
      return isInternalHost(`${a}.${b}.${c}.${d}`);
    }
  }

  // IPv6 (possibly with an embedded IPv4 tail)
  if (host.includes(":")) {
    let h = host;
    let v4tail = null;
    const tailMatch = /(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(h);
    if (tailMatch) {
      v4tail = parseIpv4(tailMatch[1]);
      if (!v4tail) return true;
      let prefix = h.slice(0, tailMatch.index);
      if (prefix.endsWith(":")) prefix += "0:0";
      else prefix += ":0:0";
      h = prefix;
    }
    let groups;
    try {
      groups = expandIpv6(h);
    } catch {
      return true; // unparseable literal: fail closed
    }
    if (!groups) return true;
    if (v4tail) {
      groups[6] = (v4tail[0] << 8) | v4tail[1];
      groups[7] = (v4tail[2] << 8) | v4tail[3];
    }
    if (groups.every((g) => g === 0)) return true; // ::
    if (groups[0] === 0 && groups.slice(1, 7).every((g) => g === 0) &&
        (groups[7] === 0 || groups[7] === 1)) return true; // ::/::1
    if (groups[0] === 0xfe80) return true; // fe80::/10
    const head = groups[0] >>> 8;
    if (head === 0xfc || head === 0xfd) return true; // fc00::/7
    // IPv4-mapped (::ffff:a.b.c.d) or IPv4-compatible (::a.b.c.d)
    if (groups.slice(0, 5).every((g) => g === 0) &&
        (groups[5] === 0xffff || groups[5] === 0)) {
      if (v4tail) return isInternalHost(v4tail.join("."));
      const a = (groups[6] >>> 8) & 0xff;
      const b = groups[6] & 0xff;
      const c = (groups[7] >>> 8) & 0xff;
      const d = groups[7] & 0xff;
      return isInternalHost(`${a}.${b}.${c}.${d}`);
    }
    return false;
  }

  return false;
}

function expandIpv6(h) {
  let head = h;
  let tail = "";
  const dc = h.indexOf("::");
  if (dc !== -1) {
    if (h.indexOf("::", dc + 1) !== -1) return null;
    head = h.slice(0, dc);
    tail = h.slice(dc + 2);
  }
  const headParts = head ? head.split(":") : [];
  const tailParts = tail ? tail.split(":") : [];
  if (headParts.some((p) => p === "" && p !== undefined) ||
      tailParts.some((p) => p === "")) return null;
  const missing = 8 - (headParts.length + tailParts.length);
  if (dc === -1 && missing !== 0) return null;
  if (missing < 0) return null;
  const parts = headParts.concat(new Array(missing).fill("0"), tailParts);
  if (parts.length !== 8) return null;
  return parts.map((p) => {
    if (!/^[0-9a-fA-F]{1,4}$/.test(p)) throw new Error("bad ipv6 group");
    return parseInt(p, 16);
  });
}

const DANGEROUS_PROTOCOLS = new Set(["javascript:", "vbscript:", "data:", "file:", "blob:"]);

// Classify a raw URL string. Returns { value, xss, ssrf }.
function classifyUrl(raw) {
  const cleaned = cleanUrlText(raw);
  if (!cleaned) return { value: "", xss: false, ssrf: false };
  const lower = cleaned.toLowerCase();
  if (lower.startsWith("//")) return { value: "", xss: true, ssrf: false };
  const colon = lower.indexOf(":");
  if (colon !== -1) {
    const proto = lower.slice(0, colon + 1);
    if (DANGEROUS_PROTOCOLS.has(proto)) return { value: "", xss: true, ssrf: false };
    if (proto !== "http:" && proto !== "https:") {
      return { value: "", xss: true, ssrf: false };
    }
  } else {
    return { value: "", xss: true, ssrf: false }; // relative URL, no scheme
  }
  let u;
  try {
    u = new URL(cleaned);
  } catch {
    return { value: "", xss: true, ssrf: false };
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") {
    return { value: "", xss: true, ssrf: false };
  }
  if (isInternalHost(u.hostname)) return { value: "", xss: false, ssrf: true };
  return { value: cleaned, xss: false, ssrf: false };
}

/* ------------------------------------------------------------------ */
/* JSON-LD: prototype-pollution cleanup, @context check, script escape */
/* ------------------------------------------------------------------ */

const POLLUTION_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function sanitizeJsonLd(input, counters) {
  const cleanTree = (node) => {
    if (Array.isArray(node)) {
      for (const item of node) cleanTree(item);
      return;
    }
    if (node && typeof node === "object") {
      for (const key of Object.keys(node)) {
        if (POLLUTION_KEYS.has(key)) {
          delete node[key];
          counters.xss++;
        } else {
          cleanTree(node[key]);
        }
      }
    }
  };
  const hasInput = input && typeof input === "object";
  const data = hasInput ? input : {};
  cleanTree(data);
  const ctx = data["@context"];
  if (hasInput && ctx !== "https://schema.org" && ctx !== "http://schema.org") {
    data["@context"] = "https://schema.org";
    counters.xss++;
  } else if (!hasInput) {
    data["@context"] = "https://schema.org";
  }
  const raw = JSON.stringify(data);
  // Dangerous script-termination / comment / line-separator content is
  // counted on the serialized payload even though it is neutralized below.
  if (/<\/script/i.test(raw)) counters.xss++;
  if (/<!--/.test(raw) || /-->/.test(raw)) counters.xss++;
  if (/\u2028/.test(raw) || /\u2029/.test(raw)) counters.xss++;
  const escaped = raw
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
  return `<script type="application/ld+json">${escaped}</script>`;
}

/* ------------------------------------------------------------------ */
/* oEmbed HTML sanitizer: whitelist parser, iframe sandbox, URL guard */
/* ------------------------------------------------------------------ */

const WHITELIST_TAGS = new Set([
  "div", "p", "span", "a", "img", "blockquote", "strong", "em", "br", "iframe",
]);
const VOID_TAGS = new Set(["img", "br"]);
const DROP_WITH_CONTENT_TAGS = new Set([
  "script", "style", "svg", "math", "object", "embed", "noscript",
  "template", "form", "textarea", "title", "xmp",
]);
const IFRAME_ALLOWED_PREFIXES = [
  "https://player.vimeo.com/",
  "https://www.youtube-nocookie.com/",
];
const DANGEROUS_ATTR_RE = /^on/i;
const DANGEROUS_ATTRS = new Set([
  "style", "srcdoc", "formaction", "action", "xlink:href",
  "data", "manifest", "background", "poster", "ping",
]);

function escapeText(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, "&quot;");
}

function parseAttrs(attrText, tag, counters) {
  const attrs = [];
  const seen = new Set();
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s">]+))?/g;
  let m;
  while ((m = re.exec(attrText)) !== null) {
    const name = m[1].toLowerCase();
    const value = m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : (m[3] || ""));
    const duplicate = seen.has(name);
    seen.add(name);
    attrs.push({ name, value, duplicate });
  }
  return attrs;
}

// Sanitize attributes for a whitelisted element.
// Returns null when the whole element must be dropped.
function sanitizeAttrs(tag, attrs, counters) {
  const out = [];
  for (const attr of attrs) {
    const { name, value, duplicate } = attr;
    const dangerous = DANGEROUS_ATTR_RE.test(name) || DANGEROUS_ATTRS.has(name);
    if (dangerous) {
      counters.xss++;
      if (duplicate) return null;
      continue;
    }
    if (duplicate) continue; // keep first occurrence of safe attributes

    if (name === "href" || name === "src") {
      const verdict = classifyUrl(value);
      if (verdict.xss) {
        counters.xss++;
        continue;
      }
      if (verdict.ssrf) {
        counters.ssrf++;
        continue;
      }
      out.push({ name, value: verdict.value });
      continue;
    }
    out.push({ name, value });
  }
  return out;
}

function sanitizeEmbedHtml(html, counters) {
  const src = String(html || "");
  const root = { tag: "#root", children: [] };
  const stack = [root];
  const dropDepth = []; // { depth, tag } markers for content-dropping elements

  // Character-level tokenizer: a tag only ends at a `>` that is not inside a
  // quoted attribute value. Regex tokenizers that scan for the next `>` can
  // be fooled by values such as title="a>b".
  const tokenize = (input) => {
    const tokens = [];
    let i = 0;
    let textStart = 0;
    const pushText = (end) => {
      if (end > textStart) tokens.push({ type: "text", text: input.slice(textStart, end) });
    };
    while (i < input.length) {
      if (input[i] !== "<") { i++; continue; }
      // comments / CDATA / declarations
      if (input.startsWith("<!--", i)) {
        const close = input.indexOf("-->", i + 4);
        pushText(i);
        i = close === -1 ? input.length : close + 3;
        textStart = i;
        continue;
      }
      if (input.startsWith("<![", i)) {
        const close = input.indexOf("]]>", i + 3);
        pushText(i);
        i = close === -1 ? input.length : close + 3;
        textStart = i;
        continue;
      }
      if (input[i + 1] === "!") {
        const close = input.indexOf(">", i + 2);
        pushText(i);
        i = close === -1 ? input.length : close + 1;
        textStart = i;
        continue;
      }
      // element tag: walk to the closing `>` honoring quotes
      let j = i + 1;
      let quote = "";
      while (j < input.length) {
        const ch = input[j];
        if (quote) {
          if (ch === quote) quote = "";
        } else if (ch === '"' || ch === "'") {
          quote = ch;
        } else if (ch === ">") {
          break;
        }
        j++;
      }
      if (j >= input.length) { i = input.length; break; }
      pushText(i);
      tokens.push({ type: "tag", text: input.slice(i, j + 1) });
      i = j + 1;
      textStart = i;
    }
    pushText(input.length);
    return tokens;
  };

  for (const tok of tokenize(src)) {
    const t = tok.text;
    if (tok.type === "text") {
      if (dropDepth.length === 0) {
        stack[stack.length - 1].children.push({ type: "text", text: t });
      }
      continue;
    }
    const closing = t[1] === "/";
    const tagMatch = /^<\/?\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(t);
    if (!tagMatch) continue;
    const tag = tagMatch[1].toLowerCase();
    const selfClosing = /\/>\s*$/.test(t);

    if (closing) {
      if (dropDepth.length && dropDepth[dropDepth.length - 1].tag === tag) {
        dropDepth.pop();
        continue;
      }
      if (DROP_WITH_CONTENT_TAGS.has(tag)) continue;
      for (let i = stack.length - 1; i >= 1; i--) {
        if (stack[i].tag === tag) {
          stack.length = i;
          break;
        }
      }
      continue;
    }

    // opening tag
    if (dropDepth.length) continue;
    if (DROP_WITH_CONTENT_TAGS.has(tag)) {
      counters.xss++;
      dropDepth.push({ depth: stack.length, tag });
      continue;
    }
    if (!WHITELIST_TAGS.has(tag)) {
      // unknown tag: drop the tag itself but keep its children
      if (!selfClosing && !VOID_TAGS.has(tag)) continue;
      continue;
    }

    const attrText = t.slice(tagMatch[0].length, selfClosing ? -2 : -1);
    let attrs = parseAttrs(attrText, tag, counters);

    if (tag === "iframe") {
      // Any event handler / srcdoc / style on an iframe is forbidden even
      // when the src itself is trusted.
      const hasDangerous = attrs.some((a) =>
        DANGEROUS_ATTR_RE.test(a.name) || DANGEROUS_ATTRS.has(a.name));
      const srcAttr = attrs.find((a) => a.name === "src");
      const rawSrc = srcAttr ? srcAttr.value : "";
      const allowed = IFRAME_ALLOWED_PREFIXES.some((p) => rawSrc.startsWith(p));
      let hostOk = false;
      if (allowed) {
        try {
          const u = new URL(rawSrc);
          hostOk = IFRAME_ALLOWED_PREFIXES.some((p) => {
            const pu = new URL(p);
            return u.protocol === "https:" && u.hostname === pu.hostname;
          });
        } catch {
          hostOk = false;
        }
      }
      if (hasDangerous || !allowed || !hostOk) {
        counters.xss++;
        if (!selfClosing) dropDepth.push({ depth: stack.length, tag });
        continue;
      }
      const safe = [{ name: "src", value: rawSrc },
                    { name: "sandbox", value: "allow-scripts allow-same-origin" }];
      const node = { type: "element", tag, attrs: safe, children: [] };
      stack[stack.length - 1].children.push(node);
      if (!selfClosing) stack.push(node);
      continue;
    }

    attrs = sanitizeAttrs(tag, attrs, counters);
    if (attrs === null) continue; // duplicate dangerous attribute: drop element
    const node = { type: "element", tag, attrs, children: [] };
    stack[stack.length - 1].children.push(node);
    if (!selfClosing && !VOID_TAGS.has(tag)) stack.push(node);
  }

  const serialize = (node) => {
    if (node.type === "text") return escapeText(node.text);
    const attrStr = node.attrs
      .map((a) => (a.value === "" ? a.name : `${a.name}="${escapeAttr(a.value)}"`))
      .join(" ");
    const inner = node.children.map(serialize).join("");
    const prefix = attrStr ? `<${node.tag} ${attrStr}>` : `<${node.tag}>`;
    if (VOID_TAGS.has(node.tag)) return prefix;
    return `${prefix}${inner}</${node.tag}>`;
  };
  return root.children.map(serialize).join("");
}

function sanitizeCard(card) {
  const counters = { xss: 0, ssrf: 0 };
  const guard = (raw) => {
    const v = classifyUrl(raw);
    if (v.xss) counters.xss++;
    if (v.ssrf) counters.ssrf++;
    return v.value;
  };
  const url = guard(card.url);
  const thumbnail_url = guard(card.thumbnail_url);
  const author_url = guard(card.author_url);
  const json_ld_script = sanitizeJsonLd(card.json_ld, counters);
  const embed_html = sanitizeEmbedHtml(card.embed_html, counters);
  return {
    ok: true,
    url,
    thumbnail_url,
    author_url,
    json_ld_script,
    embed_html,
    blocked_xss: counters.xss,
    blocked_ssrf: counters.ssrf,
  };
}

/* ------------------------------------------------------------------ */
/* Route audit: open redirects, header issues, SourceMap secrets      */
/* ------------------------------------------------------------------ */

function cleanHeaderValue(raw) {
  return cleanUrlText(raw); // same entity-loop + control-char stripping
}

function findOpenRedirects(manifest) {
  const out = [];
  for (const r of manifest.redirects || []) {
    const dest = cleanHeaderValue(r.destination);
    const lower = dest.toLowerCase();
    let hit = false;
    if (/^:[^/]+/.test(dest)) hit = true;            // dynamic capture at start
    else if (dest.startsWith("//")) hit = true;      // protocol-relative target
    else if (/^https?:\/\/:[^/]+/.test(lower)) hit = true; // dynamic external host
    else if (lower.startsWith("javascript:") || lower.startsWith("data:") ||
             lower.startsWith("vbscript:")) hit = true;
    if (hit) out.push({ source: r.source, destination: r.destination, reason: "dynamic_host_or_scheme" });
  }
  out.sort((a, b) => {
    const c = String(a.source).localeCompare(String(b.source));
    return c !== 0 ? c : String(a.destination).localeCompare(String(b.destination));
  });
  return out;
}

function findHeaderIssues(routeManifest, headerManifest) {
  const rules = [
    ...(routeManifest.headers || []),
    ...((headerManifest && headerManifest.headers) || []),
  ];
  const issues = new Set();
  const out = [];
  for (const rule of rules) {
    const lowerMap = new Map();
    for (const h of rule.headers || []) {
      lowerMap.set(String(h.key).toLowerCase(), String(h.value));
    }
    const origin = lowerMap.get("access-control-allow-origin");
    const creds = (lowerMap.get("access-control-allow-credentials") || "").toLowerCase();
    if (origin != null && origin.includes("*") && creds === "true") {
      pushIssue(rule.source, "cors_wildcard_credentials");
    }
    const csp = lowerMap.get("content-security-policy");
    if (csp != null) {
      const l = csp.toLowerCase();
      if (l.includes("'unsafe-eval'") || l.includes("'unsafe-inline'")) {
        pushIssue(rule.source, "weak_csp");
      }
    }
    if (rule.source === "/(.*)" || rule.source === "/*") {
      const nosniff = (lowerMap.get("x-content-type-options") || "").toLowerCase();
      if (nosniff !== "nosniff") pushIssue(rule.source, "missing_nosniff");
    }
  }
  function pushIssue(source, issue) {
    const key = `${source}\u0000${issue}`;
    if (!issues.has(key)) {
      issues.add(key);
      out.push({ source, issue });
    }
  }
  out.sort((a, b) => {
    const c = String(a.source).localeCompare(String(b.source));
    return c !== 0 ? c : a.issue.localeCompare(b.issue);
  });
  return out;
}

/* -------------------- Source Map VLQ decoding -------------------- */

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_LOOKUP = (() => {
  const m = new Int8Array(128).fill(-1);
  for (let i = 0; i < B64.length; i++) m[B64.charCodeAt(i)] = i;
  return m;
})();
const VLQ_SHIFT = 5;
const VLQ_CONTINUATION = 1 << 5;
const VLQ_VALUE_MASK = VLQ_CONTINUATION - 1;

function decodeVlqMappings(mappings) {
  let genLine = 0;
  let genCol = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  let segments = [];
  const pushSegment = (fields) => {
    if (fields.length >= 4) {
      segments.push({
        genLine,
        genCol,
        srcIdx,
        origLine,
        origCol,
        nameIdx: fields.length >= 5 ? nameIdx : -1,
      });
    }
  };
  let fields = [];
  let pending = 0;
  let shift = 0;
  const resetVlq = () => {
    pending = 0;
    shift = 0;
  };
  for (let i = 0; i < mappings.length; i++) {
    const ch = mappings.charCodeAt(i);
    if (ch === 59 /* ; */) {
      pushSegment(fields);
      fields = [];
      resetVlq();
      genLine++;
      genCol = 0;
      continue;
    }
    if (ch === 44 /* , */) {
      pushSegment(fields);
      fields = [];
      resetVlq();
      continue;
    }
    const digit = ch < 128 ? B64_LOOKUP[ch] : -1;
    if (digit < 0) continue;
    const cont = digit & VLQ_CONTINUATION;
    pending |= (digit & VLQ_VALUE_MASK) << shift;
    if (cont) {
      shift += VLQ_SHIFT;
      continue;
    }
    const negative = pending & 1;
    const value = negative ? -(pending >>> 1) : (pending >>> 1);
    fields.push(value);
    pending = 0;
    shift = 0;
    const pos = fields.length;
    if (pos === 1) genCol += value;
    else if (pos === 2) srcIdx += value;
    else if (pos === 3) origLine += value;
    else if (pos === 4) origCol += value;
    else if (pos === 5) nameIdx += value;
  }
  pushSegment(fields);
  return segments;
}

/* -------------------- Secret detection -------------------- */

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g },
  { kind: "github_token", re: /\bgh[pousr]_[A-Za-z0-9]{20,255}\b/g },
  { kind: "private_key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----/g },
  {
    kind: "bearer_secret",
    re: /\bbearer[_-]?secret\b\s*[:=]\s*["']?([A-Za-z0-9._\-]{6,})/gi,
  },
];
const LABEL_RE = /\b(aws_key|github_token|private_key|bearer_secret)\b\s*[:=]\s*["']([^"'\n]{4,})["']/g;
const KIND_ALIAS = {
  aws_key: "aws_key",
  github_token: "github_token",
  private_key: "private_key",
  bearer_secret: "bearer_secret",
};

function lineColAt(text, index) {
  let line = 1;
  let last = -1;
  for (let i = 0; i < index; i++) {
    if (text.charCodeAt(i) === 10) {
      line++;
      last = i;
    }
  }
  return { line, col: index - last }; // 1-based column
}

function scanSecretsInSource(sourceText) {
  const hits = [];
  for (const { kind, re } of SECRET_PATTERNS) {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(sourceText)) !== null) {
      hits.push({ kind, index: m.index });
      if (m.index === re.lastIndex) re.lastIndex++;
    }
  }
  LABEL_RE.lastIndex = 0;
  let lm;
  while ((lm = LABEL_RE.exec(sourceText)) !== null) {
    const kind = KIND_ALIAS[lm[1].toLowerCase()];
    // point at the secret value inside the quotes
    const valueStart = lm.index + lm[0].indexOf(lm[2]);
    hits.push({ kind, index: valueStart });
  }
  return hits;
}

// Build per-source sorted segment lists (mapping source position -> gen pos).
function buildSourceIndex(segments, sourceCount) {
  const bySource = new Array(sourceCount);
  for (const seg of segments) {
    if (seg.srcIdx < 0 || seg.srcIdx >= sourceCount) continue;
    if (!bySource[seg.srcIdx]) bySource[seg.srcIdx] = [];
    bySource[seg.srcIdx].push({
      genLine: seg.genLine,
      genCol: seg.genCol,
      origLine: seg.origLine,
      origCol: seg.origCol,
    });
  }
  for (const list of bySource) {
    if (list) {
      list.sort((a, b) => {
        if (a.origLine < b.origLine) return -1;
        if (a.origLine > b.origLine) return 1;
        if (a.origCol < b.origCol) return -1;
        if (a.origCol > b.origCol) return 1;
        return 0;
      });
    }
  }
  return bySource;
}

function findGenPosition(bySource, srcIdx, origLine0, origCol0) {
  const list = bySource[srcIdx];
  if (!list || list.length === 0) return null;
  // list is sorted by (origLine, origCol). Find the segment range for the
  // exact source line, then pick the greatest origCol <= target column.
  let lo = 0;
  let hi = list.length - 1;
  let lineStart = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (list[mid].origLine < origLine0) lo = mid + 1;
    else {
      hi = mid - 1;
      lineStart = mid;
    }
  }
  if (lineStart !== -1 && list[lineStart].origLine === origLine0) {
    let best = list[lineStart];
    for (let i = lineStart; i < list.length && list[i].origLine === origLine0; i++) {
      if (list[i].origCol <= origCol0) best = list[i];
      else break;
    }
    return { genLine: best.genLine + 1, genCol: best.genCol + 1 };
  }
  // No segment on that source line: use the last segment before it.
  const fallback = lineStart > 0 ? list[lineStart - 1] : list[0];
  return { genLine: fallback.genLine + 1, genCol: fallback.genCol + 1 };
}

function walkDir(dir, out) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const e of entries) {
    const full = path.join(dir, e.name);
    if (e.isDirectory()) walkDir(full, out);
    else if (e.isFile()) out.push(full);
  }
}

const MAP_REF_RE = /\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/;
const INLINE_MAP_RE = /\/\/[#@]\s*sourceMappingURL=data:application\/json(?:;charset=[^;,]+)?(;base64)?,([^\s]+)\s*$/;

function relativePosix(base, file) {
  let rel = path.relative(base, file).split(path.sep).join("/");
  return rel;
}

function analyzeSourceMap(mapObject, genFileRel, distDir, findings, seen) {
  // Index map with sections
  if (Array.isArray(mapObject.sections)) {
    for (const section of mapObject.sections) {
      const nested = section && section.map;
      if (nested && typeof nested === "object") {
        analyzeSourceMap(nested, genFileRel, distDir, findings, seen);
      }
    }
    return;
  }
  const sources = mapObject.sources || [];
  const contents = mapObject.sourcesContent || [];
  const segments = decodeVlqMappings(mapObject.mappings || "");
  const bySource = buildSourceIndex(segments, sources.length);

  for (let si = 0; si < sources.length; si++) {
    let sourceText = contents[si];
    if (typeof sourceText !== "string") {
      const srcPath = path.resolve(path.dirname(path.join(distDir, genFileRel)), sources[si]);
      try {
        sourceText = fs.readFileSync(srcPath, "utf8");
      } catch {
        sourceText = null;
      }
    }
    if (typeof sourceText !== "string") continue;
    const hits = scanSecretsInSource(sourceText);
    if (!hits.length) continue;
    for (const hit of hits) {
      const lc = lineColAt(sourceText, hit.index);
      const gp = findGenPosition(bySource, si, lc.line - 1, lc.col - 1);
      if (!gp) continue;
      const record = {
        gen_file: genFileRel,
        gen_line: gp.genLine,
        gen_col: gp.genCol,
        kind: hit.kind,
      };
      const key = `${record.gen_file}|${record.gen_line}|${record.gen_col}|${record.kind}`;
      if (!seen.has(key)) {
        seen.add(key);
        findings.push(record);
      }
    }
  }
}

function findSecretFindings(distDir, allFiles) {
  const findings = [];
  const seen = new Set();
  const codeFiles = allFiles.filter((f) => /\.(js|mjs)$/.test(f));
  const mapFiles = new Set(allFiles.filter((f) => f.endsWith(".map")));

  for (const file of codeFiles) {
    const rel = relativePosix(distDir, file);
    let text;
    try {
      text = fs.readFileSync(file, "utf8");
    } catch {
      continue;
    }
    const inline = INLINE_MAP_RE.exec(text);
    if (inline) {
      try {
        const json = inline[1]
          ? Buffer.from(decodeURIComponent(inline[2]), "base64").toString("utf8")
          : decodeURIComponent(inline[2]);
        analyzeSourceMap(JSON.parse(json), rel, distDir, findings, seen);
      } catch { /* malformed inline map */ }
      continue;
    }
    const ref = MAP_REF_RE.exec(text);
    if (ref) {
      const mapPath = path.resolve(path.dirname(file), ref[1].trim());
      if (mapFiles.has(mapPath) || fs.existsSync(mapPath)) {
        try {
          const mapObject = JSON.parse(fs.readFileSync(mapPath, "utf8"));
          analyzeSourceMap(mapObject, rel, distDir, findings, seen);
        } catch { /* malformed map */ }
      }
    }
  }

  // Standalone .map files not already reached via a code-file reference.
  for (const mapFile of mapFiles) {
    let mapObject;
    try {
      mapObject = JSON.parse(fs.readFileSync(mapFile, "utf8"));
    } catch {
      continue;
    }
    const genRel = mapObject.file
      ? relativePosix(distDir, path.resolve(path.dirname(mapFile), mapObject.file))
      : relativePosix(distDir, mapFile).replace(/\.map$/, "");
    analyzeSourceMap(mapObject, genRel, distDir, findings, seen);
  }

  findings.sort((a, b) =>
    a.gen_file.localeCompare(b.gen_file) ||
    a.gen_line - b.gen_line ||
    a.gen_col - b.gen_col ||
    a.kind.localeCompare(b.kind)
  );
  return findings;
}

function routeAudit(distDir) {
  const rp = path.join(distDir, "routes-manifest.json");
  const routeManifest = fs.existsSync(rp)
    ? JSON.parse(fs.readFileSync(rp, "utf8"))
    : {};
  const hp = path.join(distDir, "headers-manifest.json");
  const headerManifest = fs.existsSync(hp)
    ? JSON.parse(fs.readFileSync(hp, "utf8"))
    : null;

  const open_redirects = findOpenRedirects(routeManifest);
  const header_issues = findHeaderIssues(routeManifest, headerManifest);

  const allFiles = [];
  walkDir(distDir, allFiles);
  const secret_findings = findSecretFindings(distDir, allFiles);

  return { ok: true, open_redirects, header_issues, secret_findings };
}

function runBench() {
  const t0 = performance.now();
  const sampleCard = {
    url: "https://example.com/post/42",
    thumbnail_url: "https://cdn.example.com/thumb.jpg",
    author_url: "https://example.com/u/alice",
    json_ld: { "@context": "https://schema.org", "@type": "Article", headline: "Bench title", tags: ["a", "b", "c"] },
    embed_html: '<div><p>Hello <strong>world</strong> <a href="https://example.com/x">link</a></p></div>',
  };
  let count = 0;
  for (let i = 0; i < 800; i++) {
    const res = sanitizeCard(sampleCard);
    if (res.ok) count++;
  }

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-bench-"));
  const redirects = [];
  for (let i = 0; i < 6500; i++) {
    redirects.push({
      source: `/r/${i}`,
      destination: i === 10 ? ":target" : `/dest/${i}`,
    });
  }
  fs.writeFileSync(path.join(tmpDir, "routes-manifest.json"), JSON.stringify({
    redirects,
    headers: [{
      source: "/(.*)",
      headers: [
        { key: "Access-Control-Allow-Origin", value: "*" },
        { key: "Access-Control-Allow-Credentials", value: "true" },
      ],
    }],
  }));
  let audit = null;
  for (let r = 0; r < 6; r++) audit = routeAudit(tmpDir);
  fs.rmSync(tmpDir, { recursive: true, force: true });

  const seconds = (performance.now() - t0) / 1000;
  return {
    ok: true,
    cards: count,
    redirects: audit.open_redirects.length,
    header_issues: audit.header_issues.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

const [, , cmd, ...rest] = process.argv;
export { sanitizeCard, routeAudit, runBench, classifyUrl };
if (path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (cmd === "sanitize" && rest[0]) {
      console.log(JSON.stringify(sanitizeCard(JSON.parse(fs.readFileSync(rest[0], "utf8")))));
    } else if (cmd === "routeaudit" && rest[0]) {
      console.log(JSON.stringify(routeAudit(rest[0])));
    } else if (cmd === "bench") {
      console.log(JSON.stringify(runBench()));
    } else {
      console.error("usage: postguard.mjs <sanitize|routeaudit|bench> [arg]");
      process.exit(2);
    }
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: String(err && err.message || err) }));
    process.exit(1);
  }
}
