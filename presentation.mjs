import { isIP } from "node:net";

export const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
export const object = (item) => item !== null && typeof item === "object" && !Array.isArray(item);
export const list = (item) => Array.isArray(item) ? item : [];
const reserved = new Set(["__proto__", "constructor", "prototype"]);
export const identifier = (value) =>
  typeof value === "string" && /^[a-z][a-z0-9_-]{0,47}$/.test(value);

export function copyConfig(input, report) {
  if (!object(input)) throw new Error("configuration must be an object");
  const output = {};
  const stack = [[input, output]];
  while (stack.length) {
    const [from, to] = stack.pop();
    for (const [key, value] of Object.entries(from)) {
      if (reserved.has(key)) {
        report.removed_keys++;
      } else if (value !== null && typeof value === "object") {
        const child = Array.isArray(value) ? [] : {};
        to[key] = child;
        stack.push([value, child]);
      } else {
        to[key] = value;
      }
    }
  }
  return output;
}

const dnsLabel = /^[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/;
const privateSuffix = /\.(?:localhost|local|localdomain|internal|intranet|home|lan|onion|invalid|example|alt|arpa)$/;

export function publicName(hostname) {
  const name = hostname.toLowerCase().replace(/\.$/, "");
  return name.length <= 253 && name.includes(".") && !isIP(name) && !privateSuffix.test(name) &&
    name.split(".").every((label) => dnsLabel.test(label));
}

function routable(hostname) {
  const host = hostname.replace(/^\[|\]$/g, "");
  const family = isIP(host);
  if (family === 4) {
    const [a, b, c] = host.split(".").map(Number);
    return !(a === 0 || a === 10 || a === 127 || a >= 224 ||
      (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) || (a === 192 && (b === 168 ||
        (b === 0 && (c === 0 || c === 2)) || (b === 88 && c === 99))) ||
      (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) ||
      (a === 203 && b === 0 && c === 113));
  }
  if (family === 6) {
    // Only unicast global space, excluding special-purpose blocks.
    const words = host.split(":");
    const first = parseInt(words[0], 16);
    const second = parseInt(words[1] || "0", 16);
    return first >= 0x2000 && first <= 0x3fff && first !== 0x2002 && first !== 0x3fff &&
      !(first === 0x2001 && (second <= 0x1ff || second === 0xdb8));
  }
  return publicName(host);
}

// Check the raw pathname before URL parsing can normalize away segments.
function unambiguousPath(pathname) {
  let path = pathname;
  for (let layer = 0; layer < 12; layer++) {
    if (/(?:^|\/)\.{1,2}(?:[;/]|$)|%(?:23|2f|3f|5c)|[\\\x00-\x1f\x7f]/i.test(path)) return false;
    if (!/%[\da-f]{2}/i.test(path)) return true;
    try {
      path = decodeURIComponent(path);
    } catch {
      return false;
    }
  }
  return false;
}

export function httpsUrl(value) {
  if (typeof value !== "string" || !/^https:\/\//i.test(value) ||
      /[\s\\\p{Cc}\p{Cf}]/u.test(value)) return null;
  const raw = /^https:\/\/([^/?#]+)([^?#]*)/i.exec(value);
  if (!raw || raw[1].includes("@") || !unambiguousPath(raw[2])) return null;
  try {
    const url = new URL(value);
    if (url.username || url.password || !routable(url.hostname)) return null;
    return url;
  } catch {
    return null;
  }
}

// Message origins are exact HTTPS origins.  Unlike thumbnail/action targets,
// the host policy is itself the trust boundary, so private/local origins are
// syntactically valid when the host explicitly grants them.
export function httpsOrigin(value) {
  if (typeof value !== "string" || !/^https:\/\//i.test(value) ||
      /[\s\\\p{Cc}\p{Cf}]/u.test(value)) return null;
  if (!/^https:\/\/[^/?#]+\/?$/i.test(value)) return null;
  const authority = /^https:\/\/([^/?#]+)\/?$/i.exec(value)?.[1];
  if (!authority || authority.includes("@")) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return url.origin;
  } catch {
    return null;
  }
}

const entities = new Map(Object.entries({
  amp: "&", AMP: "&", lt: "<", LT: "<", gt: ">", GT: ">", quot: '"', QUOT: '"', apos: "'",
  colon: ":", semi: ";", sol: "/", bsol: "\\", period: ".", commat: "@",
  Tab: "\t", NewLine: "\n", nbsp: "\u00a0", copy: "©", reg: "®", ndash: "–", mdash: "—", hellip: "…",
}));
const reference = /&(?:#x([\da-f]+);?|#(\d+);?|([a-z][a-z\d]*);|((?:amp|AMP|lt|LT|gt|GT|quot|QUOT))(?![a-z\d=]))/gi;
function decoded(value) {
  if (!value.includes("&")) return value;
  // Bound the amount of work on nested references. An unresolved URL fails the URL policy.
  for (let pass = 0; pass < 12; pass++) {
    const next = value.replace(reference, (match, hexadecimal, decimal, named, legacy) => {
      if (named || legacy) return entities.get(named ?? legacy) ?? match;
      const code = hexadecimal ? parseInt(hexadecimal, 16) : Number(decimal);
      return code > 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff)
        ? String.fromCodePoint(code) : "\ufffd";
    });
    if (next === value) return next;
    value = next;
  }
  return value;
}
const encodeText = (value) => value.replace(/[&<>]/g, (char) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;"})[char]);
const encodeAttribute = (value) => encodeText(value).replace(/"/g, "&quot;");

const colors = /^(?:#[\da-f]{3,4}|#[\da-f]{6}|#[\da-f]{8}|transparent|currentcolor|black|white|red|green|blue|navy|teal|gray|grey|silver|maroon|purple|orange|yellow|olive|lime|aqua|fuchsia)$/i;
const length = "(?:0|(?:\\d{1,3}(?:\\.\\d{1,2})?)(?:px|em|rem|%))";
const spacing = new RegExp(`^${length}(?: ${length}){0,3}$`, "i");
const size = new RegExp(`^${length}$`, "i");
const declarations = new Map([
  ["color", colors], ["background-color", colors], ["border-color", colors],
  ["font-weight", /^(?:normal|bold|[1-9]00)$/i],
  ["font-style", /^(?:normal|italic|oblique)$/i],
  ["text-align", /^(?:left|right|center|justify|start|end)$/i],
  ["text-decoration", /^(?:none|underline|line-through)$/i],
  ["font-size", size], ["width", size], ["max-width", size], ["padding", spacing], ["margin", spacing],
]);

function* cssDeclarations(text) {
  let start = 0;
  let depth = 0;
  let quote = "";
  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    if (char === "\\") {
      index++;
    } else if (quote) {
      if (char === quote) quote = "";
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === "(") {
      depth++;
    } else if (char === ")") {
      depth = Math.max(0, depth - 1);
    } else if (char === ";" && depth === 0) {
      yield text.slice(start, index);
      start = index + 1;
    }
  }
  if (!quote && depth === 0) yield text.slice(start);
}

export function cleanStyle(input) {
  if (typeof input !== "string") return "";
  const text = decoded(input).replace(/\/\*[\s\S]*?(?:\*\/|$)/g, " ");
  const kept = [];
  for (const declaration of cssDeclarations(text)) {
    const split = declaration.indexOf(":");
    if (split < 0) continue;
    const property = declaration.slice(0, split).trim().toLowerCase();
    const raw = declaration.slice(split + 1).trim().replace(/[\t\n\f\r ]+/g, " ");
    if (declarations.get(property)?.test(raw)) kept.push(`${property}: ${raw}`);
  }
  return kept.join("; ");
}

const sharedTags = "a b blockquote br code div em h1 h2 h3 hr i img li ol p pre small span strong u ul";
const suppress = new Set("applet audio button canvas details dialog embed form frame frameset iframe marquee noembed noframes noscript object plaintext script select style svg math template textarea title video xmp".split(" "));
const rawText = new Set("iframe noembed noframes noscript script style textarea title xmp".split(" "));
const voidTags = new Set(["br", "hr", "img", "embed", "frame"]);
export const mailTags = new Set((sharedTags + " center table tbody td th thead tr").split(" "));
export const cardTags = new Set((sharedTags + " button figure figcaption section").split(" "));

function tagEnd(text, start) {
  let quote = "";
  for (let cursor = start; cursor < text.length; cursor++) {
    const char = text[cursor];
    if (quote) {
      if (char === quote) quote = "";
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === ">") {
      return cursor;
    }
  }
  return -1;
}

function renderStart(tag, body) {
  const attributes = [];
  const seen = new Set();
  const pattern = /([^\s="'<>\/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
  for (const match of body.matchAll(pattern)) {
    const name = match[1].toLowerCase();
    if (seen.has(name)) continue;
    seen.add(name);
    const value = decoded(match[2] ?? match[3] ?? match[4] ?? "");
    let allowed;
    if ((tag === "a" && name === "href") || (tag === "img" && name === "src")) {
      const url = httpsUrl(value);
      allowed = url ? url.href : tag === "a" && /^#[\w-]+$/.test(value) ? value : null;
    } else if (name === "style") {
      allowed = cleanStyle(value) || null;
    } else if (name === "title" || name === "aria-label" || (tag === "img" && name === "alt")) {
      allowed = value.replace(/[\p{Cc}\p{Cf}]/gu, "");
    } else if (((tag === "img" || tag === "table") && (name === "width" || name === "height") ||
      (tag === "td" || tag === "th") && (name === "colspan" || name === "rowspan")) &&
      /^[1-9]\d{0,3}$/.test(value)) {
      allowed = value;
    }
    if (allowed != null) attributes.push(` ${name}="${encodeAttribute(allowed)}"`);
  }
  if (tag === "img" && !attributes.some((attribute) => attribute.startsWith(' src="'))) return "";
  if (tag === "button") attributes.push(' type="button"');
  return `<${tag}${attributes.join("")}>`;
}

export function cleanMarkup(input, tags) {
  if (typeof input !== "string") return "";
  const output = [];
  const open = [];
  const hidden = [];
  const boundary = /<(\/?)([a-z][a-z\d:-]*)(?=[\t\n\f\r />])/iy;
  const commentEnd = /--!?>/g;
  function addText(value) {
    if (!hidden.length) output.push(encodeText(decoded(value).replace(/\u0000/g, "")));
  }
  let position = 0;
  while (position < input.length) {
    const start = input.indexOf("<", position);
    if (start < 0) {
      addText(input.slice(position));
      break;
    }
    addText(input.slice(position, start));
    const raw = hidden.at(-1);
    if (rawText.has(raw) || raw === "plaintext") {
      boundary.lastIndex = start;
      const match = boundary.exec(input);
      if (raw === "plaintext" || !match?.[1] || match[2].toLowerCase() !== raw) {
        position = start + 1;
        continue;
      }
    }
    if (input.startsWith("<!--", start)) {
      const after = start + 4;
      if (input[after] === ">" || input.startsWith("->", after)) {
        position = input.indexOf(">", after) + 1;
      } else {
        commentEnd.lastIndex = after;
        position = commentEnd.exec(input) ? commentEnd.lastIndex : input.length;
      }
      continue;
    }
    if (input[start + 1] === "!" || input[start + 1] === "?") {
      const end = input.indexOf(">", start + 2);
      position = end < 0 ? input.length : end + 1;
      continue;
    }
    boundary.lastIndex = start;
    const match = boundary.exec(input);
    if (!match) {
      addText("<");
      position = start + 1;
      continue;
    }
    const attrs = boundary.lastIndex;
    const end = tagEnd(input, attrs);
    if (end < 0) break;
    position = end + 1;
    const tag = match[2].toLowerCase();
    const closing = match[1] === "/";
    if (hidden.length) {
      if (closing && tag === raw) hidden.pop();
      else if (!closing && suppress.has(tag) && !voidTags.has(tag)) hidden.push(tag);
      continue;
    }
    if (!tags.has(tag)) {
      if (!closing && suppress.has(tag) && !voidTags.has(tag)) hidden.push(tag);
      continue;
    }
    if (closing) {
      const index = open.lastIndexOf(tag);
      if (index >= 0) while (open.length > index) output.push(`</${open.pop()}>`);
    } else {
      output.push(renderStart(tag, input.slice(attrs, end)));
      if (!voidTags.has(tag)) open.push(tag);
    }
  }
  while (open.length) output.push(`</${open.pop()}>`);
  return output.join("");
}
