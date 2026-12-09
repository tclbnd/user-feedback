// Offline presentation sanitization: allowlist validation for domains,
// mail addresses and URLs, plus a small dependency-free HTML/style cleaner.

export const list = (value) => (Array.isArray(value) ? value : []);
export const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

// control-char check implemented via code points in hasForbiddenChars
export const ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
const HEADER_NAME_RE = /^X-[A-Za-z0-9-]+$/i;
const EMAIL_RE = /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$/;
const DOMAIN_LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

export function hasForbiddenChars(value) {
  if (typeof value !== "string") return false;
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f) || code === 0x2028 || code === 0x2029) return true;
  }
  return false;
}

export function isEmailAddress(value) {
  if (typeof value !== "string" || value.length === 0 || value.length > 254) return false;
  if (!/^[\x21-\x7E]+$/.test(value)) return false; // single ASCII address, no spaces/controls
  const at = value.indexOf("@");
  if (at <= 0 || at !== value.lastIndexOf("@")) return false;
  return EMAIL_RE.test(value);
}

export function normalizeDomain(value) {
  if (typeof value !== "string") return null;
  let domain = value.trim().toLowerCase();
  if (!domain || domain.includes("\\") || domain.includes("/")) return null;
  if (domain.endsWith(".")) domain = domain.slice(0, -1);
  if (!domain || domain.length > 253) return null;
  const labels = domain.split(".");
  if (labels.some((label) => label.length === 0 || !DOMAIN_LABEL_RE.test(label))) return null;
  return domain;
}

export function normalizeSenderDomains(values) {
  const domains = new Set();
  for (const value of list(values)) {
    const domain = normalizeDomain(value);
    if (domain) domains.add(domain);
  }
  return [...domains].sort();
}

export function domainMatchesApproved(domain, approved) {
  const normalized = normalizeDomain(domain);
  if (!normalized) return false;
  return approved.some((allowed) => normalized === allowed || normalized.endsWith("." + allowed));
}

export function validateSender(from, approvedDomains) {
  if (!isEmailAddress(from)) return { ok: false, domain: null };
  const domain = from.slice(from.lastIndexOf("@") + 1);
  return { ok: domainMatchesApproved(domain, approvedDomains), domain: normalizeDomain(domain) };
}

// --- network location classification (no DNS / network access) -------------

function ipv4ToInt(host) {
  const parts = host.split(".");
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = (value * 256 + octet) >>> 0;
  }
  return value;
}

const IPV4_CIDRS = [
  [0, 8], [0x0a000000, 8], [0x64400000, 10], [0x7f000000, 8],
  [0xa9fe0000, 16], [0xac100000, 12], [0xc0000000, 24], [0xc0000200, 24],
  [0xc0a80000, 16], [0xc0586300, 24], [0xc6120000, 15], [0xc6336400, 24],
  [0xcb007100, 24], [0xe0000000, 4], [0xf0000000, 4],
];

function isReservedIpv4(host) {
  const value = ipv4ToInt(host);
  if (value === null) return false;
  return IPV4_CIDRS.some(([base, bits]) => {
    const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
    return (value & mask) === (base & mask);
  });
}

function isReservedIpv6(address) {
  const addr = address.toLowerCase();
  if (addr === "::" || addr === "::1") return true;
  const firstGroup = addr.split(":")[0];
  const first = /^[0-9a-f]{1,4}$/.test(firstGroup) ? parseInt(firstGroup, 16) : null;
  if (first !== null && (first & 0xffc0) === 0xfe80) return true; // fe80::/10
  if (addr.startsWith("fc") || addr.startsWith("fd")) return true; // fc00::/7
  if (addr.startsWith("ff")) return true; // multicast ff00::/8
  if (addr.startsWith("2001:db8")) return true; // documentation
  const mapped = /(?:^|:)(\d{1,3}(?:\.\d{1,3}){3})$/.exec(addr); // IPv4-mapped
  if (mapped) return isReservedIpv4(mapped[1]);
  return false;
}

function hostIsPrivateOrReserved(hostname) {
  const host = hostname.toLowerCase();
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  if (host.startsWith("[")) {
    const end = host.indexOf("]");
    return end > 1 ? isReservedIpv6(host.slice(1, end)) : false;
  }
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return isReservedIpv4(host);
  return false;
}

function decodeHtmlEntities(value) {
  return value.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (entity, code) => {
    if (code[0] === "#") {
      const hex = code[1] === "x" || code[1] === "X";
      const point = parseInt(code.slice(hex ? 2 : 1), hex ? 16 : 10);
      return Number.isFinite(point) ? String.fromCodePoint(point) : entity;
    }
    const named = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };
    return Object.hasOwn(named, code.toLowerCase()) ? named[code.toLowerCase()] : entity;
  });
}

const PAGE_FRAGMENT_RE = /^#[A-Za-z0-9][A-Za-z0-9_-]*$/;
export function isPageFragment(value) {
  return typeof value === "string" && PAGE_FRAGMENT_RE.test(value);
}

// Validates an explicit public HTTPS address. Returns the parsed URL or null.
// Both the literal text and the parsed result are checked so encoding tricks
// cannot smuggle private hosts, user info or ambiguous paths past the check.
export function httpsUrl(value) {
  if (typeof value !== "string" || !/^https:\/\//i.test(value)) return null;
  if (/[\\\s\x00-\x1F\x7F]/.test(value)) return null;
  let url;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || !url.hostname) return null;
  if (url.username !== "" || url.password !== "") return null;
  const authority = value.slice(8).split(/[/?#]/, 1)[0];
  if (authority.includes("@")) return null; // empty userinfo such as https://@host/
  const pathLiteral = value.slice(8).split(/[?#]/, 1)[0];
  for (const segment of pathLiteral.split("/")) {
    let decoded;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return null;
    }
    if (decoded === "." || decoded === ".." || decoded.includes("/") || decoded.includes("\\")) return null;
    if (hasForbiddenChars(decoded)) return null;
  }
  if (hostIsPrivateOrReserved(url.hostname)) return null;
  return url;
}

// --- static style declarations -------------------------------------------

const STYLE_PROPERTIES = new Set([
  "color", "background-color",
  "font-family", "font-size", "font-weight", "font-style", "line-height",
  "text-align", "vertical-align",
  "text-decoration", "text-decoration-line", "text-decoration-color", "text-decoration-style",
  "width", "max-width", "min-width",
  "padding", "padding-top", "padding-right", "padding-bottom", "padding-left",
  "margin", "margin-top", "margin-right", "margin-bottom", "margin-left",
  "border-spacing", "letter-spacing", "word-spacing",
]);
const STYLE_VALUE_ALLOWED_RE = /^[A-Za-z0-9\s#.,()%_\-:/'!"!]+$/;
const STYLE_DANGEROUS_RE = /url\s*\(|expression|javascript:|vbscript:|data:|@import|behavior|-moz-binding|[\x00-\x1F\x7F-\x9F{}<>\\]/i;

export function sanitizeStyle(value) {
  if (typeof value !== "string") return "";
  const kept = [];
  for (const declaration of value.split(";")) {
    const match = /^\s*([A-Za-z-]+)\s*:\s*([\s\S]*)$/.exec(declaration);
    if (!match) continue;
    const property = match[1].toLowerCase();
    if (!STYLE_PROPERTIES.has(property)) continue;
    let declValue = match[2].trim().replace(/\s+/g, " ");
    if (!declValue) continue;
    if (STYLE_DANGEROUS_RE.test(declValue)) continue;
    if (!STYLE_VALUE_ALLOWED_RE.test(declValue)) continue;
    kept.push(`${property}: ${declValue}`);
  }
  return kept.join("; ");
}

// --- tiny HTML parser / serializer ---------------------------------------

const VOID_TAGS = new Set(["br", "hr", "img", "col", "wbr"]);
const RAW_TEXT_TAGS = new Set(["script", "style", "textarea", "title"]);
const DROP_CONTAINER_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "form", "svg", "math",
  "link", "meta", "base", "template", "audio", "video", "source", "track",
  "canvas", "applet", "frame", "frameset", "noframes", "input",
]);
const DIMENSION_RE = /^\d+(?:\.\d+)?(?:px|%)?$/i;
const INTEGER_RE = /^\d+$/;
const TOKEN_RE = /^[A-Za-z0-9_-]+$/;
const COLOR_ATTR_RE = /^(?:#[0-9a-f]{3,8}|[a-z]{1,40}|rgb(?:a)?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(?:,\s*(?:0|1|0?\.\d+)\s*)?\))$/i;
const ALIGN_VALUES = new Set(["left", "right", "center", "justify", "top", "middle", "bottom", "baseline"]);

function parseTagAt(html, index) {
  let j = index + 1;
  let closing = false;
  if (html[j] === "/") {
    closing = true;
    j++;
  }
  while (j < html.length && /\s/.test(html[j])) j++;
  const nameStart = j;
  while (j < html.length && /[A-Za-z0-9-]/.test(html[j])) j++;
  const tag = html.slice(nameStart, j);
  if (!tag) return null;
  const attrs = [];
  let selfClosing = false;
  while (j < html.length) {
    const ch = html[j];
    if (ch === ">") { j++; break; }
    if (ch === "/" && html[j + 1] === ">") { selfClosing = true; j += 2; break; }
    if (/\s/.test(ch)) { j++; continue; }
    const attrStart = j;
    while (j < html.length && !/[\s=/>"']/.test(html[j])) j++;
    const name = html.slice(attrStart, j);
    let attrValue = "";
    while (j < html.length && /\s/.test(html[j])) j++;
    if (html[j] === "=") {
      j++;
      while (j < html.length && /\s/.test(html[j])) j++;
      if (html[j] === '"' || html[j] === "'") {
        const quote = html[j];
        j++;
        const valueStart = j;
        while (j < html.length && html[j] !== quote) j++;
        attrValue = html.slice(valueStart, j);
        if (html[j] === quote) j++;
      } else {
        const valueStart = j;
        while (j < html.length && !/[\s>]/.test(html[j])) j++;
        attrValue = html.slice(valueStart, j);
      }
    }
    if (name) attrs.push({ name, value: attrValue });
  }
  return { tag, attrs, selfClosing, closing, next: j };
}

function parseHtml(html) {
  const root = { type: "root", children: [] };
  const stack = [root];
  let i = 0;
  while (i < html.length) {
    if (html[i] !== "<") {
      const next = html.indexOf("<", i);
      const end = next === -1 ? html.length : next;
      stack[stack.length - 1].children.push({ type: "text", value: html.slice(i, end) });
      i = end;
      continue;
    }
    if (html.startsWith("<!--", i)) {
      const end = html.indexOf("-->", i + 4);
      i = end === -1 ? html.length : end + 3;
      continue;
    }
    if (html[i + 1] === "!") {
      const end = html.indexOf(">", i + 2);
      i = end === -1 ? html.length : end + 1;
      continue;
    }
    const token = parseTagAt(html, i);
    if (!token) {
      stack[stack.length - 1].children.push({ type: "text", value: "<" });
      i++;
      continue;
    }
    if (token.closing) {
      const wanted = token.tag.toLowerCase();
      for (let k = stack.length - 1; k >= 1; k--) {
        if (stack[k].tag.toLowerCase() === wanted) {
          stack.length = k;
          break;
        }
      }
      i = token.next;
      continue;
    }
    const element = { type: "element", tag: token.tag, attrs: token.attrs, children: [] };
    stack[stack.length - 1].children.push(element);
    const lowerTag = token.tag.toLowerCase();
    if (VOID_TAGS.has(lowerTag) || token.selfClosing) {
      i = token.next;
      continue;
    }
    if (RAW_TEXT_TAGS.has(lowerTag)) {
      const close = new RegExp(`</${lowerTag}(?:\\s[^>]*)?>`, "i");
      const rest = html.slice(token.next);
      const match = close.exec(rest);
      if (match) {
        element.children.push({ type: "text", value: rest.slice(0, match.index) });
        i = token.next + match.index + match[0].length;
      } else {
        element.children.push({ type: "text", value: rest });
        i = html.length;
      }
      continue;
    }
    stack.push(element);
    i = token.next;
  }
  return root.children;
}

function escapeAttribute(value) {
  return String(value).replace(/"/g, "&quot;");
}

function attrMap(element) {
  const map = new Map();
  for (const attr of element.attrs) {
    const name = attr.name.toLowerCase();
    if (!map.has(name)) map.set(name, attr.value ?? "");
  }
  return map;
}

function dimensionAttribute(value) {
  return DIMENSION_RE.test(value) ? value : null;
}

function safeAnchorHref(rawValue) {
  const decoded = decodeHtmlEntities(rawValue);
  if (isPageFragment(decoded)) return decoded;
  const url = httpsUrl(decoded);
  return url ? url.href : null;
}

function safeImageSrc(rawValue) {
  const url = httpsUrl(decodeHtmlEntities(rawValue));
  return url ? url.href : null;
}

function serializeElement(element) {
  const tag = element.tag.toLowerCase();
  if (DROP_CONTAINER_TAGS.has(tag)) return "";
  const attrs = attrMap(element);

  if (tag === "img") {
    const srcRaw = attrs.get("src");
    if (srcRaw === undefined) return "";
    const src = safeImageSrc(srcRaw);
    if (!src) return ""; // images only survive with a safe public source
    const parts = [`src="${escapeAttribute(src)}"`];
    const alt = attrs.get("alt");
    if (alt !== undefined) parts.push(`alt="${escapeAttribute(alt)}"`);
    for (const name of ["width", "height"]) {
      const value = dimensionAttribute(attrs.get(name) ?? "");
      if (value) parts.push(`${name}="${value}"`);
    }
    const style = sanitizeStyle(attrs.get("style") ?? "");
    if (style) parts.push(`style="${escapeAttribute(style)}"`);
    const title = attrs.get("title");
    if (title !== undefined) parts.push(`title="${escapeAttribute(title)}"`);
    return `<${element.tag} ${parts.join(" ")}>`;
  }

  const renderedAttrs = [];
  const keep = (name, value) => {
    if (value === undefined || value === null || value === "") return;
    renderedAttrs.push(` ${name}="${escapeAttribute(value)}"`);
  };

  const style = sanitizeStyle(attrs.get("style") ?? "");
  if (style) keep("style", style);
  if (TOKEN_RE.test(attrs.get("id") ?? "")) keep("id", attrs.get("id"));
  const title = attrs.get("title");
  if (title !== undefined) keep("title", title);

  if (tag === "a") {
    const hrefRaw = attrs.get("href");
    if (hrefRaw !== undefined) {
      const href = safeAnchorHref(hrefRaw);
      if (href) keep("href", href);
    }
    if (TOKEN_RE.test(attrs.get("name") ?? "")) keep("name", attrs.get("name"));
  } else if (tag === "td" || tag === "th") {
    for (const name of ["colspan", "rowspan"]) {
      const value = attrs.get(name) ?? "";
      if (INTEGER_RE.test(value) && Number(value) >= 1) keep(name, value);
    }
    for (const name of ["width", "height"]) {
      const value = dimensionAttribute(attrs.get(name) ?? "");
      if (value) keep(name, value);
    }
    const align = (attrs.get("align") ?? "").toLowerCase();
    if (ALIGN_VALUES.has(align)) keep("align", align);
    const valign = (attrs.get("valign") ?? "").toLowerCase();
    if (ALIGN_VALUES.has(valign)) keep("valign", valign);
    const bgcolor = attrs.get("bgcolor") ?? "";
    if (COLOR_ATTR_RE.test(bgcolor)) keep("bgcolor", bgcolor);
  } else if (tag === "table") {
    for (const name of ["width", "height"]) {
      const value = dimensionAttribute(attrs.get(name) ?? "");
      if (value) keep(name, value);
    }
    const align = (attrs.get("align") ?? "").toLowerCase();
    if (ALIGN_VALUES.has(align)) keep("align", align);
    const bgcolor = attrs.get("bgcolor") ?? "";
    if (COLOR_ATTR_RE.test(bgcolor)) keep("bgcolor", bgcolor);
    for (const name of ["border", "cellpadding", "cellspacing"]) {
      const value = attrs.get(name) ?? "";
      if (INTEGER_RE.test(value)) keep(name, value);
    }
  } else if (tag === "col" || tag === "colgroup") {
    const width = dimensionAttribute(attrs.get("width") ?? "");
    if (width) keep("width", width);
    const span = attrs.get("span") ?? "";
    if (INTEGER_RE.test(span) && Number(span) >= 1) keep("span", span);
  } else if (tag === "tr") {
    const align = (attrs.get("align") ?? "").toLowerCase();
    if (ALIGN_VALUES.has(align)) keep("align", align);
    const bgcolor = attrs.get("bgcolor") ?? "";
    if (COLOR_ATTR_RE.test(bgcolor)) keep("bgcolor", bgcolor);
  } else if (tag === "hr") {
    const width = dimensionAttribute(attrs.get("width") ?? "");
    if (width) keep("width", width);
    const align = (attrs.get("align") ?? "").toLowerCase();
    if (ALIGN_VALUES.has(align)) keep("align", align);
  }

  const inner = element.children.map(serializeNode).join("");
  if (VOID_TAGS.has(tag)) return `<${element.tag}${renderedAttrs.join("")}>`;
  return `<${element.tag}${renderedAttrs.join("")}>${inner}</${element.tag}>`;
}

function serializeNode(node) {
  if (node.type === "text") return node.value; // entity references are preserved verbatim
  return serializeElement(node);
}

// Sanitizes an HTML body fragment. Non-string input is emptied.
export function cleanMarkup(value) {
  if (typeof value !== "string") return "";
  return parseHtml(value).map(serializeNode).join("");
}

// Deep-removes prototype-poisoning keys at every level. Returns deleted count.
export function stripReservedKeys(node) {
  if (node === null || typeof node !== "object") return 0;
  let removed = 0;
  for (const key of Object.keys(node)) {
    if (key === "__proto__" || key === "constructor" || key === "prototype") {
      delete node[key];
      removed++;
    } else {
      removed += stripReservedKeys(node[key]);
    }
  }
  return removed;
}

export { HEADER_NAME_RE };
