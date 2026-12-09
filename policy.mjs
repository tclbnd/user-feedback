// Shared policy primitives: structural guards, URL policy, HTML sanitizer.
// Zero third-party dependencies, fully offline.

export const idPattern = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
export const RESERVED_KEYS = ["__proto__", "constructor", "prototype"];

export const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const object = (value) => record(value) ? value : {};
export const list = (value) => Array.isArray(value) ? value : [];

// Recursively remove prototype-pollution keys from every nested object/array.
export function scrubKeys(value, count) {
  if (Array.isArray(value)) {
    for (const item of value) scrubKeys(item, count);
    return value;
  }
  if (!record(value)) return value;
  for (const name of RESERVED_KEYS) {
    if (Object.hasOwn(value, name)) {
      delete value[name];
      count.removed_keys++;
    }
  }
  for (const key of Object.keys(value)) scrubKeys(value[key], count);
  return value;
}

const CONTROL_CHARS = /[\x00-\x1f\x7f]/;
const AMBIGUOUS_PATH = /(^|[/\\])\.\.([/\\]|$)|%2e%2e|%252e|\\|\x00|\x1f|\x7f/i;

function isInternal(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  if (host === "internal" || host.endsWith(".internal")) return true;
  if (host.endsWith(".local") || host.endsWith(".localhostdomain")) return true;
  if (/\.(home|lan|corp|intranet|private)$/.test(host)) return true;
  if (host.startsWith("[") && host.endsWith("]")) {
    const addr = host.slice(1, -1).toLowerCase();
    if (addr === "::1" || addr.startsWith("fe80:") || addr.startsWith("fc") ||
        addr.startsWith("fd") || addr.startsWith("::ffff:127.") || addr.startsWith("::ffff:10.") ||
        addr.startsWith("::ffff:192.168.") || /^::ffff:172\.(1[6-9]|2\d|3[01])\./.test(addr)) return true;
    return false;
  }
  const parts = host.split(".");
  if (parts.every((part) => /^\d+$/.test(part))) {
    if (parts.length !== 4) return true;
    const [a, b] = parts.map(Number);
    if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && (b === 168 || (b === 0 && parts[2] === "0"))) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
    return false;
  }
  if (/^0x[0-9a-f]+$/i.test(host) || /^0[0-7]+$/.test(host) || /^\d+$/.test(host)) return true;
  return false;
}

// Metadata URL policy: explicit public HTTPS, plus site-relative paths for covers.
export function safeUrl(value, relative = false) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (relative && value.startsWith("/")) {
    if (value.startsWith("//")) return false;
    return !AMBIGUOUS_PATH.test(value);
  }
  let url;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== "https:") return false;
  if (url.username !== "" || url.password !== "") return false;
  if (!url.hostname || isInternal(url.hostname)) return false;
  if (url.port && !/^\d{1,5}$/.test(url.port)) return false;
  if (AMBIGUOUS_PATH.test(url.pathname)) return false;
  return true;
}

// href/src policy: public HTTPS, unambiguous relative path, or in-page anchor.
export function safeLink(value) {
  if (typeof value !== "string") return false;
  const trimmed = value.trim();
  if (trimmed.length === 0 || CONTROL_CHARS.test(trimmed)) return false;
  if (trimmed.startsWith("#")) return trimmed.length > 1;
  if (trimmed.startsWith("/")) {
    if (trimmed.startsWith("//")) return false;
    return !AMBIGUOUS_PATH.test(trimmed);
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(trimmed) && !trimmed.startsWith("https:")) return false;
  if (trimmed.includes("\\") || AMBIGUOUS_PATH.test(trimmed)) return false;
  let url;
  try {
    url = new URL(trimmed, "https://site.invalid/");
  } catch {
    return false;
  }
  if (url.protocol !== "https:") return false;
  if (url.username !== "" || url.password !== "") return false;
  if (url.hostname === "site.invalid") return !AMBIGUOUS_PATH.test(url.pathname);
  return !isInternal(url.hostname);
}

/* ------------------------------------------------------------------ */
/* HTML sanitizer: tokenizer -> tree -> allowlisted tree -> serializer */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0",
  copy: "\u00a9", reg: "\u00ae", trade: "\u2122", hellip: "\u2026",
  mdash: "\u2014", ndash: "\u2013", lsquo: "\u2018", rsquo: "\u2019",
  ldquo: "\u201c", rdquo: "\u201d", laquo: "\u00ab", raquo: "\u00bb",
};

function decodeEntities(text) {
  return text.replace(/&(#x?[0-9a-f]+|[a-z][a-z0-9]*);?/gi, (match, code) => {
    if (code[0] === "#") {
      let point;
      if (code[1] === "x" || code[1] === "X") point = parseInt(code.slice(2), 16);
      else point = parseInt(code.slice(1), 10);
      if (!Number.isFinite(point) || point < 0 || point > 0x10ffff ||
          (point >= 0xd800 && point <= 0xdfff)) return "";
      try { return String.fromCodePoint(point); } catch { return ""; }
    }
    const named = NAMED_ENTITIES[code.toLowerCase()];
    return named === undefined ? match : named;
  });
}

const BLOCKED_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "form", "input", "button",
  "textarea", "select", "option", "link", "meta", "base", "svg", "math",
  "noscript", "template", "slot", "canvas", "audio", "video", "source", "track",
]);
const RAW_TAGS = new Set(["script", "style", "textarea", "title"]);
const VOID_TAGS = new Set(["img", "br", "hr", "input", "source", "meta", "link",
  "area", "base", "col", "embed", "param", "track", "wbr"]);
const ALLOWED_TAGS = new Set([
  "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
  "code", "ul", "ol", "li", "dl", "dt", "dd", "a", "img", "figure", "figcaption",
  "strong", "em", "b", "i", "u", "s", "sub", "sup", "small", "abbr", "cite",
  "mark", "time", "span", "div", "section", "article", "header", "footer",
  "aside", "main", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
  "caption", "colgroup", "col",
]);

const TOKEN_RE = /<!--[\s\S]*?(?:--!?>|$)|<\/?[a-zA-Z][^>]*>?|<!\[CDATA\[[\s\S]*?\]\]>|<![^>]*>?|<\?[\s\S]*?(?:\?>|$)/g;
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*("([^"]*)"|'([^']*)'|[^\s">]+))?/g;
const PARSE_DEPTH_LIMIT = 256;

function parseHtml(input) {
  const root = { type: "root", children: [] };
  const stack = [root];
  let index = 0;
  const top = () => stack[stack.length - 1];

  while (index < input.length) {
    const angle = input.indexOf("<", index);
    if (angle === -1) {
      top().children.push({ type: "text", value: decodeEntities(input.slice(index)) });
      break;
    }
    if (angle > index) {
      top().children.push({ type: "text", value: decodeEntities(input.slice(index, angle)) });
      index = angle;
    }
    TOKEN_RE.lastIndex = index;
    const match = TOKEN_RE.exec(input);
    if (!match || match.index !== index) {
      top().children.push({ type: "text", value: "<" });
      index++;
      continue;
    }
    const token = match[0];
    index = match.index + token.length;
    if (token.startsWith("<!--") || token.startsWith("<![CDATA[") ||
        token.startsWith("<!") || token.startsWith("<?")) continue;
    const closing = token[1] === "/";
    const nameMatch = /^<\/?\s*([a-zA-Z][-a-zA-Z0-9:_]*)/.exec(token);
    if (!nameMatch) continue;
    const tag = nameMatch[1].toLowerCase();
    if (BLOCKED_TAGS.has(tag)) {
      if (!closing && RAW_TAGS.has(tag)) {
        const re = new RegExp("</\\s*" + tag + "\\s*>", "i");
        const close = re.exec(input.slice(index));
        if (close) index += close.index + close[0].length;
        else index = input.length;
      }
      continue;
    }
    if (closing) {
      for (let depth = stack.length - 1; depth >= 1; depth--) {
        if (stack[depth].tag === tag) {
          stack.length = depth;
          break;
        }
      }
      continue;
    }
    const selfClose = /\/\s*>$/.test(token);
    const attrs = {};
    const attrText = token.slice(nameMatch[0].length,
      token.endsWith("/>") ? -2 : token.endsWith(">") ? -1 : token.length);
    let attrMatch;
    ATTR_RE.lastIndex = 0;
    while ((attrMatch = ATTR_RE.exec(attrText))) {
      const attrName = attrMatch[1].toLowerCase();
      const attrValue = attrMatch[3] !== undefined ? attrMatch[3]
        : attrMatch[4] !== undefined ? attrMatch[4]
        : attrMatch[2] !== undefined ? attrMatch[2] : "";
      attrs[attrName] = decodeEntities(attrValue);
    }
    const node = { type: "element", tag, attrs, children: [] };
    if ((tag === "li" || tag === "dt" || tag === "dd") &&
        stack.some((frame) => frame.tag === tag)) {
      for (let depth = stack.length - 1; depth >= 1; depth--) {
        if (stack[depth].tag === tag) {
          stack.length = depth;
          break;
        }
      }
    }
    top().children.push(node);
    if (!selfClose && !VOID_TAGS.has(tag) && stack.length < PARSE_DEPTH_LIMIT) {
      stack.push(node);
    }
  }
  return root;
}

const ALLOWED_ATTRS = {
  a: new Set(["href", "title", "id", "style"]),
  img: new Set(["src", "alt", "title", "id", "style"]),
  time: new Set(["datetime", "id", "style"]),
  col: new Set(["span", "id", "style"]),
  td: new Set(["colspan", "rowspan", "id", "style"]),
  th: new Set(["colspan", "rowspan", "id", "style"]),
};
const DEFAULT_ATTRS = new Set(["id", "style"]);

const COLOR_RE = /^(?:[a-zA-Z]{2,20}|#[0-9a-fA-F]{3,8}|rgba?\(\s*\d{1,3}\s*(?:,\s*\d{1,3}\s*){0,2}(?:,\s*(?:0|1|0?\.\d+)\s*)?\))$/;
const STYLE_RULES = {
  color: COLOR_RE,
  "background-color": COLOR_RE,
  "text-align": /^(?:left|right|center|justify|start|end)$/,
  "font-weight": /^(?:normal|bold|bolder|lighter|[1-9]00)$/,
  "text-decoration": /^(?:none|underline|overline|line-through(?:\s+(?:underline|overline))?)$/,
};
const STYLE_ORDER = ["color", "background-color", "text-align", "font-weight", "text-decoration"];

export function cleanStyle(input) {
  if (typeof input !== "string") return "";
  const kept = [];
  for (const declaration of input.split(";")) {
    const at = declaration.indexOf(":");
    if (at === -1) continue;
    const prop = declaration.slice(0, at).trim().toLowerCase();
    const value = declaration.slice(at + 1).trim();
    const rule = STYLE_RULES[prop];
    if (!rule || !rule.test(value) || /[<>]|expression|javascript:/i.test(value)) continue;
    kept.push(prop + ": " + value);
  }
  kept.sort((one, two) =>
    STYLE_ORDER.indexOf(one.split(": ")[0]) - STYLE_ORDER.indexOf(two.split(": ")[0]));
  return kept.join("; ");
}

const ID_RE = /^[A-Za-z][\w-]{0,63}$/;

function filterNode(node) {
  if (node.type === "text") return { type: "text", value: node.value };
  if (node.type !== "element" || BLOCKED_TAGS.has(node.tag) || !ALLOWED_TAGS.has(node.tag)) return null;
  const allowedAttrs = ALLOWED_ATTRS[node.tag] || DEFAULT_ATTRS;
  const attrs = {};
  for (const [name, value] of Object.entries(node.attrs)) {
    if (!allowedAttrs.has(name)) continue;
    if (name === "href" || name === "src") {
      if (safeLink(value)) attrs[name] = value;
      continue;
    }
    if (name === "style") {
      const style = cleanStyle(value);
      if (style) attrs.style = style;
      continue;
    }
    if (name === "id") {
      if (ID_RE.test(value)) attrs.id = value;
      continue;
    }
    attrs[name] = value;
  }
  return { type: "element", tag: node.tag, attrs, children: [] };
}

// Iterative allowlist walk so deeply nested markup cannot overflow the stack.
function sanitizeTree(root) {
  const result = { type: "root", children: [] };
  const stack = [{ source: root, target: result }];
  while (stack.length) {
    const { source, target } = stack.pop();
    for (const child of source.children || []) {
      const filtered = filterNode(child);
      if (!filtered) continue;
      target.children.push(filtered);
      if (child.type === "element" && !VOID_TAGS.has(child.tag)) {
        stack.push({ source: child, target: filtered });
      }
    }
  }
  return result;
}

function escapeText(value) {
  return value.replace(/&(?!(#x?[0-9a-f]+|[a-z][a-z0-9]*);)/gi, "&amp;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function escapeAttr(value) {
  return escapeText(value).replace(/"/g, "&quot;");
}

function serializeTree(root) {
  const out = [];
  const stack = [];
  for (let i = root.children.length - 1; i >= 0; i--) stack.push(root.children[i]);
  while (stack.length) {
    const node = stack.pop();
    if (node.type === "close") {
      out.push("</" + node.tag + ">");
      continue;
    }
    if (node.type === "text") {
      out.push(escapeText(node.value));
      continue;
    }
    const attrText = Object.entries(node.attrs)
      .map(([name, value]) => " " + name + '="' + escapeAttr(value) + '"').join("");
    if (VOID_TAGS.has(node.tag)) {
      out.push("<" + node.tag + attrText + ">");
      continue;
    }
    out.push("<" + node.tag + attrText + ">");
    stack.push({ type: "close", tag: node.tag });
    for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i]);
  }
  return out.join("");
}

export function cleanHtml(input) {
  if (typeof input !== "string") return "";
  const tree = parseHtml(input);
  return serializeTree(sanitizeTree(tree));
}
