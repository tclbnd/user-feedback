import { isIP } from "node:net";

export const list = (value) => (Array.isArray(value) ? value : []);
export const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const reservedKey = (name) => ["__proto__", "constructor", "prototype"].includes(String(name).toLowerCase());

export function stripReserved(input) {
  let count = 0;
  const root = record(input) ? input : {};
  const queue = [root];
  for (const current of queue) {
    for (const key of Object.keys(current)) {
      if (reservedKey(key)) {
        delete current[key];
        count += 1;
      } else if (current[key] !== null && typeof current[key] === "object") {
        queue.push(current[key]);
      }
    }
  }
  return { config: root, count };
}

function publicHost(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  if (host.startsWith("[")) {
    const literal = host.slice(1, -1);
    return /^[23][\da-f]{3}:/i.test(literal)
      && !/^(?:2001:(?:0?|db8|2|1[0-9a-f]|2[0-9a-f]):|2002:|3fff:)/i.test(literal);
  }
  if (isIP(host) === 4) {
    const [a, b, c] = host.split(".").map(Number);
    return !(a === 0 || a === 10 || a === 127 || a >= 224
      || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254)
      || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
      || (a === 192 && b === 0 && [0, 2].includes(c))
      || (a === 198 && ([18, 19].includes(b) || (b === 51 && c === 100)))
      || (a === 203 && b === 0 && c === 113));
  }
  return host.length <= 253 && host.split(".").length >= 2
    && host.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))
    && !/(?:^|\.)(?:localhost|local|internal|lan|home|onion|test-local|invalid)$/.test(host);
}

export function clearPath(raw) {
  let path = raw;
  for (let i = 0; i <= 6; i += 1) {
    if (path.includes("\\") || /[\x00-\x20\x7f]/.test(path)
      || path.startsWith("//") || path.split("/").includes("..")) return false;
    if (!/%[\da-f]{2}/i.test(path)) return true;
    try {
      path = decodeURIComponent(path);
    } catch {
      return false;
    }
  }
  return false;
}

export function publicUrl(raw, originOnly = false) {
  if (typeof raw !== "string" || /[\x00-\x20\x7f\\]/.test(raw)) return null;
  const parts = /^https:\/\/([^/?#]+)([^?#]*)([?#].*)?$/i.exec(raw);
  if (!parts || /[@*%]/.test(parts[1]) || !clearPath(parts[2])) return null;
  if (originOnly && (parts[3] || !["", "/"].includes(parts[2]))) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password || !publicHost(url.hostname)) return null;
    return originOnly ? url.origin : raw;
  } catch {
    return null;
  }
}

// Static style sanitization.
const COLOR_NAMES = new Set([
  "black", "silver", "gray", "grey", "white", "maroon", "red", "purple",
  "fuchsia", "green", "lime", "olive", "yellow", "navy", "blue", "teal",
  "aqua", "orange",
]);

function isColorValue(value) {
  const v = value.trim().toLowerCase();
  if (COLOR_NAMES.has(v)) return true;
  return /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(v);
}

function isFontWeightValue(value) {
  return /^(?:normal|bold|bolder|lighter|[1-9][0-9]{2}|1000)$/i.test(value.trim());
}

function isFontFamilyValue(value) {
  const v = value.trim();
  if (v === "" || /[{}<>()[\]:;@!\\]/.test(v) || /url\s*\(|expression|javascript/i.test(v)) return false;
  for (const entry0 of v.split(",")) {
    const entry = entry0.trim();
    if (entry === "") return false;
    if (/^("[^"]*"|\x27[^\x27]*\x27)$/.test(entry)) continue;
    if (!/^[a-z0-9][a-z0-9\s_-]*$/i.test(entry)) return false;
  }
  return true;
}

function isTextAlignValue(value) {
  return /^(?:left|right|center|justify)$/i.test(value.trim());
}

const STYLE_VALIDATORS = {
  color: isColorValue,
  "background-color": isColorValue,
  "font-weight": isFontWeightValue,
  "font-family": isFontFamilyValue,
  "text-align": isTextAlignValue,
};

export function cleanStyle(input) {
  if (typeof input !== "string") return "";
  const accepted = new Map();
  for (const declaration of input.split(";")) {
    const colon = declaration.indexOf(":");
    if (colon < 0) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const value = declaration.slice(colon + 1).trim();
    const validate = STYLE_VALIDATORS[property];
    if (!validate || !validate(value)) continue;
    let canonical = value;
    if (property === "color" || property === "background-color" || property === "font-weight"
      || property === "text-align") {
      canonical = value.toLowerCase();
    }
    accepted.set(property, canonical);
  }
  return [...accepted.entries()].map(([property, value]) => property + ": " + value).join("; ");
}

// Markup sanitization.
const NAMED_REFERENCES = {
  amp: "&", lt: "<", gt: ">", quot: "\"", apos: "\x27", nbsp: " ",
};

export function decodeCharacterReferences(input) {
  let current = String(input);
  for (let round = 0; round < 8; round += 1) {
    const next = current.replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]{1,31});/g, (whole, reference) => {
      if (reference.charAt(0) === "#") {
        const hex = reference.charAt(1) === "x" || reference.charAt(1) === "X";
        const code = parseInt(hex ? reference.slice(2) : reference.slice(1), hex ? 16 : 10);
        if (!Number.isInteger(code) || code <= 0 || code > 0x10ffff
          || (code >= 0xd800 && code <= 0xdfff)) {
          return whole;
        }
        return String.fromCodePoint(code);
      }
      const named = NAMED_REFERENCES[reference.toLowerCase()];
      return named === undefined ? whole : named;
    });
    if (next === current) break;
    current = next;
  }
  return current;
}

function escapeText(text) {
  return String(text).replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

function escapeAttribute(text) {
  return escapeText(text).replaceAll("&", "&amp;").replaceAll("\"", "&quot;");
}

function normalizeTarget(raw) {
  if (typeof raw !== "string") return null;
  return decodeCharacterReferences(raw)
    .replace(/[\t\n\r\f\v\0-\x1f\x7f]/g, "")
    .trim();
}

function safeAnchorTarget(raw) {
  const value = normalizeTarget(raw);
  if (value === null || value === "") return null;
  if (value.charAt(0) === "#") return /[\s\\]/.test(value) ? null : value;
  if (value.charAt(0) === "/") {
    if (value.charAt(1) === "/" || value.includes("\\")) return null;
    if (!clearPath(value.split(/[?#]/, 1)[0])) return null;
    return value;
  }
  if (/^https:/i.test(value) && publicUrl(value, false)) return value;
  return null;
}

function safeImageTarget(raw) {
  const value = normalizeTarget(raw);
  if (value === null || value === "" || value.charAt(0) === "#") return null;
  if (value.charAt(0) === "/") {
    if (value.charAt(1) === "/" || value.includes("\\")) return null;
    if (!clearPath(value.split(/[?#]/, 1)[0])) return null;
    return value;
  }
  return /^https:/i.test(value) && publicUrl(value, false) ? value : null;
}

const ALLOWED_TAGS = new Set([
  "p", "br", "h1", "h2", "h3", "h4", "h5", "h6",
  "ul", "ol", "li", "b", "strong", "i", "em", "a", "img",
]);
const VOID_TAGS = new Set(["br", "img"]);
const DANGEROUS_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "template", "svg", "math",
  "form", "input", "button", "textarea", "select", "option", "link", "meta",
  "base", "title", "head", "body", "html", "noscript", "noembed", "noframes",
  "frame", "frameset", "applet", "audio", "video", "source", "track", "canvas",
  "param", "area", "col", "colgroup", "picture", "portal", "fencedframe",
]);

function scanTag(source, start) {
  let i = start + 1;
  let closing = false;
  if (source.charAt(i) === "/") {
    closing = true;
    i += 1;
  }
  const nameStart = i;
  while (i < source.length && /[a-zA-Z0-9-]/.test(source.charAt(i))) i += 1;
  if (i === nameStart) return null;
  const name = source.slice(nameStart, i).toLowerCase();
  const attributes = [];
  let selfClosing = false;
  while (i < source.length) {
    const current = source.charAt(i);
    if (current === ">") {
      i += 1;
      break;
    }
    if (current === "/") {
      let j = i + 1;
      while (j < source.length && /\s/.test(source.charAt(j))) j += 1;
      if (source.charAt(j) === ">") {
        selfClosing = true;
        i = j + 1;
        break;
      }
      i += 1;
      continue;
    }
    if (/\s/.test(current)) {
      i += 1;
      continue;
    }
    const attributeStart = i;
    while (i < source.length && !/[\s=/>]/.test(source.charAt(i))) i += 1;
    const attributeName = source.slice(attributeStart, i).toLowerCase();
    let attributeValue = null;
    while (i < source.length && /\s/.test(source.charAt(i))) i += 1;
    if (source.charAt(i) === "=") {
      i += 1;
      while (i < source.length && /\s/.test(source.charAt(i))) i += 1;
      const quote = source.charAt(i);
      if (quote === "\"" || quote === "\x27") {
        i += 1;
        const valueStart = i;
        while (i < source.length && source.charAt(i) !== quote) i += 1;
        attributeValue = source.slice(valueStart, i);
        if (source.charAt(i) === quote) i += 1;
      } else {
        const valueStart = i;
        while (i < source.length && !/[\s>]/.test(source.charAt(i))) i += 1;
        attributeValue = source.slice(valueStart, i);
      }
    }
    if (attributeName !== "") attributes.push({ name: attributeName, value: attributeValue });
  }
  return { name, closing, selfClosing, attributes, end: i };
}

function commentEnd(source, from) {
  const standard = source.indexOf("-->", from);
  const bang = source.indexOf("--!>", from);
  let end = -1;
  if (standard !== -1) end = standard + 3;
  if (bang !== -1 && (end === -1 || bang + 4 < end)) end = bang + 4;
  return end === -1 ? source.length : end;
}

function attributeValue(tag, name) {
  for (const attribute of tag.attributes) {
    if (attribute.name === name) return attribute.value;
  }
  return null;
}

function renderAllowedOpen(tag) {
  const name = tag.name;
  if (name === "br") return "<br>";
  if (name === "img") {
    const src = safeImageTarget(attributeValue(tag, "src"));
    if (src === null) return null;
    let rendered = "<img src=\"" + escapeAttribute(src) + "\"";
    const alt = attributeValue(tag, "alt");
    if (alt !== null) {
      rendered += " alt=\"" + escapeAttribute(decodeCharacterReferences(alt)) + "\"";
    }
    const title = attributeValue(tag, "title");
    if (title !== null) {
      const titleText = decodeCharacterReferences(title);
      if (titleText !== "") rendered += " title=\"" + escapeAttribute(titleText) + "\"";
    }
    return rendered + ">";
  }
  if (name === "a") {
    let rendered = "<a";
    const href = safeAnchorTarget(attributeValue(tag, "href"));
    if (href !== null) rendered += " href=\"" + escapeAttribute(href) + "\"";
    const title = attributeValue(tag, "title");
    if (title !== null) {
      const titleText = decodeCharacterReferences(title);
      if (titleText !== "") rendered += " title=\"" + escapeAttribute(titleText) + "\"";
    }
    return rendered + ">";
  }
  const title = attributeValue(tag, "title");
  if (title !== null) {
    const titleText = decodeCharacterReferences(title);
    if (titleText !== "") return "<" + name + " title=\"" + escapeAttribute(titleText) + "\">";
  }
  return "<" + name + ">";
}

export function cleanMarkup(input) {
  if (typeof input !== "string") return "";
  const source = input;
  let output = "";
  const stack = [];
  const currentlySkipping = () => stack.some((frame) => frame.skip);

  let i = 0;
  while (i < source.length) {
    if (source.charAt(i) !== "<") {
      let j = i + 1;
      while (j < source.length && source.charAt(j) !== "<") j += 1;
      if (!currentlySkipping()) output += escapeText(source.slice(i, j));
      i = j;
      continue;
    }
    if (source.startsWith("<!--", i)) {
      i = commentEnd(source, i + 4);
      continue;
    }
    const following = source.charAt(i + 1);
    if (following === "!" || following === "?") {
      const greater = source.indexOf(">", i + 2);
      i = greater === -1 ? source.length : greater + 1;
      continue;
    }
    if (following === "/" || /[a-zA-Z]/.test(following || "")) {
      const tag = scanTag(source, i);
      if (tag === null) {
        if (!currentlySkipping()) output += escapeText("<");
        i += 1;
        continue;
      }
      i = tag.end;
      if (tag.closing) {
        for (let k = stack.length - 1; k >= 0; k -= 1) {
          if (stack[k].name === tag.name) {
            const frame = stack[k];
            if (!frame.skip && ALLOWED_TAGS.has(frame.name) && !VOID_TAGS.has(frame.name)) {
              output += "</" + frame.name + ">";
            }
            stack.length = k;
            break;
          }
        }
        continue;
      }
      if (currentlySkipping()) {
        stack.push({ name: tag.name, skip: true });
        continue;
      }
      if (DANGEROUS_TAGS.has(tag.name)) {
        if (!VOID_TAGS.has(tag.name)) stack.push({ name: tag.name, skip: true });
        continue;
      }
      if (!ALLOWED_TAGS.has(tag.name)) {
        if (!tag.selfClosing) stack.push({ name: tag.name, skip: false, unwrap: true });
        continue;
      }
      const rendered = renderAllowedOpen(tag);
      if (rendered === null) continue;
      output += rendered;
      if (!VOID_TAGS.has(tag.name) && !tag.selfClosing) {
        stack.push({ name: tag.name, skip: false });
      }
      continue;
    }
    if (!currentlySkipping()) output += escapeText("<");
    i += 1;
  }
  return output;
}
