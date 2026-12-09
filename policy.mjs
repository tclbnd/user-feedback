export const idPattern = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
export const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const object = (value) => record(value) ? value : {};
export const list = (value) => Array.isArray(value) ? value : [];

const RESERVED = ["__proto__", "constructor", "prototype"];
export { RESERVED };

// Recursively remove prototype-pollution keys from any plain structure.
export function scrubKeys(value, report) {
  if (Array.isArray(value)) {
    for (const item of value) scrubKeys(item, report);
    return;
  }
  if (!record(value)) return;
  for (const name of RESERVED) {
    if (Object.hasOwn(value, name)) {
      delete value[name];
      report.removed_keys++;
    }
  }
  for (const item of Object.values(value)) scrubKeys(item, report);
}

const INTERNAL_SUFFIXES = [".internal", ".local", ".localhost", ".corp", ".lan", ".home"];

function parseIpv4(host) {
  const parts = host.split(".");
  if (parts.length !== 4) return null;
  const out = [];
  for (const part of parts) {
    if (!/^[0-9]{1,3}$/.test(part)) return null;
    const n = Number(part);
    if (n > 255 || (part.length > 1 && part[0] === "0")) return null;
    out.push(n);
  }
  return out;
}

function isInternalHost(host) {
  const lower = host.toLowerCase().replace(/\.$/, "");
  if (lower === "localhost" || INTERNAL_SUFFIXES.some((suffix) => lower.endsWith(suffix))) return true;
  if (lower.startsWith("[") && lower.endsWith("]")) {
    const addr = lower.slice(1, -1);
    if (addr === "::1" || addr.startsWith("fc") || addr.startsWith("fd") ||
        addr.startsWith("fe80") || addr.startsWith("100::")) return true;
    return false;
  }
  const ip = parseIpv4(lower);
  if (ip) {
    const [a, b] = ip;
    if (a === 10 || a === 127 || a === 0) return true;
    if (a === 169 && b === 254) return true; // link local
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && (b === 168 || b === 0)) return true;
    if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT
    if (a >= 224) return true; // multicast / reserved
  }
  return false;
}

// Public, unambiguous HTTPS endpoints only.
export function safeUrl(value) {
  if (typeof value !== "string" || value.length === 0 || value.includes("\\")) return false;
  let url;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== "https:") return false;
  if (url.username !== "" || url.password !== "") return false;
  if (url.hostname === "" || isInternalHost(url.hostname)) return false;
  if (url.port !== "") return false;
  if (url.hash.includes("..")) return false;
  const segments = url.pathname.split("/").filter((segment) => segment !== "");
  if (segments.length === 0 || segments.some((segment) => segment === "." || segment === "..")) {
    return false;
  }
  return true;
}

// Resources inside hint/help content: licensed HTTPS, root-relative paths, or
// in-page anchors. Relative paths are allowed for local assets.
export function safeResource(value) {
  if (typeof value !== "string" || value.length === 0 || value.includes("\\")) return false;
  if (value.startsWith("#")) return /^#[A-Za-z0-9._~%!$&'()*+,;=:@?/-]*$/.test(value);
  if (value.startsWith("/")) {
    if (value.startsWith("//")) return false;
    const segments = value.split("#")[0].split("?")[0].split("/");
    return segments.every((segment) => segment !== "." && segment !== "..");
  }
  const head = value.slice(0, 8).toLowerCase();
  if (head === "https://") return safeUrl(value);
  if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return false; // any other scheme
  // Plain relative path.
  const segments = value.split("#")[0].split("?")[0].split("/");
  return segments.every((segment) => segment !== "." && segment !== "..");
}

const ACTIVE_TAGS = new Set(["script", "iframe", "object", "embed", "form", "style", "link", "meta"]);
const VOID_TAGS = new Set(["br", "img", "hr", "input"]);
const ALLOWED_TAGS = new Set([
  "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
  "ul", "ol", "li", "blockquote", "pre", "code",
  "a", "img", "strong", "em", "b", "i", "u", "span", "div", "input",
]);

function escapeText(text) {
  // Preserve existing well-formed entities so repeated sanitization is stable.
  return text
    .replace(/&(?!#?[A-Za-z0-9]+;)/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}
function escapeAttribute(text) {
  return escapeText(text).replace(/"/g, "&quot;");
}

function parseAttributes(raw) {
  const attributes = [];
  let i = 0;
  while (i < raw.length) {
    while (i < raw.length && /\s/.test(raw[i])) i++;
    if (i >= raw.length) break;
    const start = i;
    while (i < raw.length && !/[\s=/>]/.test(raw[i])) i++;
    const name = raw.slice(start, i).toLowerCase();
    let value = "";
    while (i < raw.length && /\s/.test(raw[i])) i++;
    if (raw[i] === "=") {
      i++;
      while (i < raw.length && /\s/.test(raw[i])) i++;
      if (raw[i] === '"' || raw[i] === "'") {
        const quote = raw[i++];
        const begin = i;
        while (i < raw.length && raw[i] !== quote) i++;
        value = raw.slice(begin, i);
        if (raw[i] === quote) i++;
      } else {
        const begin = i;
        while (i < raw.length && !/[\s>]/.test(raw[i])) i++;
        value = raw.slice(begin, i);
      }
    }
    if (name !== "") attributes.push([name, value]);
  }
  return attributes;
}

function render(node) {
  if (node.type === "text") return node.value; // already entity-escaped at build time
  const tag = node.tag;
  const parts = ["<" + tag];
  for (const [name, value] of node.attributes) {
    parts.push(" " + name + '="' + escapeAttribute(value) + '"');
  }
  if (VOID_TAGS.has(tag)) return parts.join("") + ">";
  return parts.join("") + ">" + node.children.map(render).join("") + "</" + tag + ">";
}

// Whitelist HTML sanitizer. Active containers (and everything inside them) are
// removed; unknown tags are unwrapped; comments and declarations are dropped.
// Re-running on the output yields identical content.
export function cleanHtml(input) {
  if (typeof input !== "string") return "";
  const root = { tag: "#root", children: [] };
  const stack = [root];
  let i = 0;
  const consumeActive = (name) => {
    // Raw-text element: find the matching close tag, accounting for nested
    // openings of the same element. Content such as "a < b" is not parsed.
    const openPattern = new RegExp("<" + name + "(?=[\\s>/])", "gi");
    const closePattern = new RegExp("</" + name + "\\s*>", "gi");
    let depth = 1;
    let cursor = i;
    while (cursor < input.length) {
      openPattern.lastIndex = cursor;
      closePattern.lastIndex = cursor;
      const nextOpen = openPattern.exec(input);
      const nextClose = closePattern.exec(input);
      if (!nextClose) {
        i = input.length;
        return;
      }
      if (nextOpen && nextOpen.index < nextClose.index) {
        depth++;
        cursor = nextOpen.index + nextOpen[0].length;
      } else {
        depth--;
        cursor = nextClose.index + nextClose[0].length;
        if (depth === 0) {
          i = cursor;
          return;
        }
      }
    }
    i = input.length;
  };
  while (i < input.length) {
    const open = input.indexOf("<", i);
    if (open === -1) {
      stack[stack.length - 1].children.push({ type: "text", value: escapeText(input.slice(i)) });
      break;
    }
    if (open > i) {
      stack[stack.length - 1].children.push({ type: "text", value: escapeText(input.slice(i, open)) });
    }
    const close = input.indexOf(">", open);
    if (close === -1) {
      stack[stack.length - 1].children.push({ type: "text", value: escapeText(input.slice(open)) });
      break;
    }
    const tagContent = input.slice(open + 1, close);
    const firstChar = tagContent[0] ?? "";
    const isMarkup = tagContent.startsWith("!") || tagContent.startsWith("/") ||
      /[A-Za-z]/.test(firstChar);
    if (!isMarkup) {
      // A "<" not followed by a tag name is literal text, e.g. "5 < 10".
      stack[stack.length - 1].children.push(
        { type: "text", value: escapeText(input.slice(open, close + 1)) });
      i = close + 1;
      continue;
    }
    i = close + 1;
    if (tagContent.startsWith("!")) {
      // Comments, DOCTYPE and conditional comments are presentation noise.
      continue;
    }
    if (tagContent.startsWith("/")) {
      const name = tagContent.slice(1).trim().toLowerCase().split(/\s/)[0];
      if (!ALLOWED_TAGS.has(name)) continue;
      for (let level = stack.length - 1; level > 0; level--) {
        if (stack[level].tag === name) {
          stack.length = level;
          break;
        }
      }
      continue;
    }
    const selfClosing = tagContent.endsWith("/");
    const body = selfClosing ? tagContent.slice(0, -1) : tagContent;
    const nameEnd = body.search(/[\s/]/);
    const name = (nameEnd === -1 ? body : body.slice(0, nameEnd)).toLowerCase();
    if (ACTIVE_TAGS.has(name)) {
      // The whole active container, including its raw inner content, is gone.
      if (!selfClosing && !VOID_TAGS.has(name)) consumeActive(name);
      continue;
    }
    if (!ALLOWED_TAGS.has(name)) continue;
    const node = { type: "element", tag: name, attributes: [], children: [] };
    for (const [attr, value] of parseAttributes(nameEnd === -1 ? "" : body.slice(nameEnd))) {
      if (attr === "href" && name === "a") {
        if (safeResource(value)) node.attributes.push(["href", value]);
      } else if (attr === "src" && name === "img") {
        if (safeResource(value)) node.attributes.push(["src", value]);
      } else if (attr === "alt" && name === "img") {
        node.attributes.push(["alt", value]);
      }
    }
    stack[stack.length - 1].children.push(node);
    if (!VOID_TAGS.has(name) && !selfClosing) stack.push(node);
  }
  return root.children.map(render).join("");
}

const NAMED_COLORS = new Set([
  "aliceblue", "antiquewhite", "aqua", "aquamarine", "azure", "beige", "bisque", "black",
  "blanchedalmond", "blue", "blueviolet", "brown", "burlywood", "cadetblue", "chartreuse",
  "chocolate", "coral", "cornflowerblue", "cornsilk", "crimson", "cyan", "darkblue",
  "darkcyan", "darkgoldenrod", "darkgray", "darkgreen", "darkgrey", "darkkhaki",
  "darkmagenta", "darkolivegreen", "darkorange", "darkorchid", "darkred", "darksalmon",
  "darkseagreen", "darkslateblue", "darkslategray", "darkslategrey", "darkturquoise",
  "darkviolet", "deeppink", "deepskyblue", "dimgray", "dimgrey", "dodgerblue", "firebrick",
  "floralwhite", "forestgreen", "fuchsia", "gainsboro", "ghostwhite", "gold", "goldenrod",
  "gray", "green", "greenyellow", "grey", "honeydew", "hotpink", "indianred", "indigo",
  "ivory", "khaki", "lavender", "lavenderblush", "lawngreen", "lemonchiffon", "lightblue",
  "lightcoral", "lightcyan", "lightgoldenrodyellow", "lightgray", "lightgreen", "lightgrey",
  "lightpink", "lightsalmon", "lightseagreen", "lightskyblue", "lightslategray",
  "lightslategrey", "lightsteelblue", "lightyellow", "lime", "limegreen", "linen", "magenta",
  "maroon", "mediumaquamarine", "mediumblue", "mediumorchid", "mediumpurple", "mediumseagreen",
  "mediumslateblue", "mediumspringgreen", "mediumturquoise", "mediumvioletred", "midnightblue",
  "mintcream", "mistyrose", "moccasin", "navajowhite", "navy", "oldlace", "olive", "olivedrab",
  "orange", "orangered", "orchid", "palegoldenrod", "palegreen", "paleturquoise",
  "palevioletred", "papayawhip", "peachpuff", "peru", "pink", "plum", "powderblue", "purple",
  "rebeccapurple", "red", "rosybrown", "royalblue", "saddlebrown", "salmon", "sandybrown",
  "seagreen", "seashell", "sienna", "silver", "skyblue", "slateblue", "slategray",
  "slategrey", "snow", "springgreen", "steelblue", "tan", "teal", "thistle", "tomato",
  "turquoise", "violet", "wheat", "white", "whitesmoke", "yellow", "yellowgreen",
]);

function cleanColor(raw) {
  const value = raw.trim().toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(value) || /^#[0-9a-f]{4}$/.test(value) ||
      /^#[0-9a-f]{6}$/.test(value) || /^#[0-9a-f]{8}$/.test(value)) return value;
  if (NAMED_COLORS.has(value)) return value;
  const func = value.match(/^([a-z]+)\(([^)]*)\)$/);
  if (func) {
    const name = func[1];
    const args = func[2].split(",").map((part) => part.trim());
    const norm = (n) => n.replace(/^0+(?=\d)/, "");
    if (name === "rgb" && args.length === 3 && args.every((a) => /^\d{1,3}$/.test(a) && Number(a) <= 255)) {
      return "rgb(" + args.map(norm).join(", ") + ")";
    }
    if (name === "rgba" && args.length === 4 &&
        args.slice(0, 3).every((a) => /^\d{1,3}$/.test(a) && Number(a) <= 255) &&
        /^(0|1|0?\.\d+)$/.test(args[3])) {
      return "rgba(" + args.slice(0, 3).map(norm).join(", ") + ", " + args[3] + ")";
    }
    if ((name === "hsl" || name === "hsla") &&
        /^\d{1,3}$/.test(args[0]) && Number(args[0]) <= 360 &&
        /^(100|[1-9]?\d)%$/.test(args[1]) && /^(100|[1-9]?\d)%$/.test(args[2])) {
      if (name === "hsl" && args.length === 3) {
        return "hsl(" + [norm(args[0]), args[1], args[2]].join(", ") + ")";
      }
      if (name === "hsla" && args.length === 4 && /^(0|1|0?\.\d+)$/.test(args[3])) {
        return "hsla(" + [norm(args[0]), args[1], args[2]].join(", ") + ", " + args[3] + ")";
      }
    }
  }
  return null;
}

// Keep only static color / alignment / weight declarations and canonicalize
// each surviving declaration to "property: value".
export function cleanStyle(input) {
  if (typeof input !== "string") return "";
  const kept = [];
  for (const declaration of input.split(";")) {
    const colon = declaration.indexOf(":");
    if (colon === -1) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const rawValue = declaration.slice(colon + 1).trim();
    if (rawValue === "") continue;
    if (property === "color") {
      const color = cleanColor(rawValue);
      if (color) kept.push("color: " + color);
    } else if (property === "text-align" &&
        ["left", "right", "center", "justify", "start", "end"].includes(rawValue.toLowerCase())) {
      kept.push("text-align: " + rawValue.toLowerCase());
    } else if (property === "font-weight") {
      const weight = rawValue.toLowerCase();
      if (weight === "normal" || weight === "bold" ||
          /^[1-9]00$/.test(weight) && Number(weight) >= 100 && Number(weight) <= 900) {
        kept.push("font-weight: " + weight);
      }
    }
  }
  return kept.join("; ");
}
