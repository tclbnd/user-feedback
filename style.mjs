// Offline vector-style validator and sanitizer (style spec version 8 subset).

const RESERVED = new Set(["__proto__", "constructor", "prototype"]);

const FILTER_OPS = new Set((
  "all any ! == != < <= > >= in !in has !has get geometry-type id zoom " +
  "literal match case coalesce to-string to-number downcase upcase " +
  "number string boolean + - * / %"
).split(" "));

const ALLOWED_TAGS = new Set((
  "a b br code div em i li ol p small span strong ul"
).split(" "));

const DROP_CONTAINERS = new Set([
  "iframe", "object", "embed", "video", "audio", "canvas", "svg",
  "math", "applet", "frame", "frameset", "portal", "script",
]);

const VOID_TAGS = new Set(["area", "base", "br", "col", "embed", "hr", "img",
  "input", "link", "meta", "param", "source", "track", "wbr"]);

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", semi: ";", equals: "=", sol: "/", bsol: "\\", num: "#",
  dollar: "$", plus: "+", comma: ",", period: ".", hyphen: "-",
  lowbar: "_", tilde: "~", quest: "?", lpar: "(", rpar: ")",
  lbrack: "[", rbrack: "]", lbrace: "{", rbrace: "}",
  percent: "%", ast: "*", at: "@", caret: "^",
  tab: "\t", newline: "\n",
  copy: "©", reg: "®", trade: "™", hellip: "…",
  laquo: "«", raquo: "»", lsquo: "‘", rsquo: "’",
  ldquo: "“", rdquo: "”", deg: "°", middot: "·",
};

const NAMED_COLORS = new Set([
  "black", "silver", "gray", "grey", "white", "maroon", "red", "purple",
  "fuchsia", "green", "lime", "olive", "yellow", "navy", "blue", "teal",
  "aqua", "orange", "aliceblue", "antiquewhite", "aquamarine", "azure",
  "beige", "bisque", "blanchedalmond", "blueviolet", "brown", "burlywood",
  "cadetblue", "chartreuse", "chocolate", "coral", "cornflowerblue",
  "cornsilk", "crimson", "cyan", "darkblue", "darkcyan", "darkgoldenrod",
  "darkgray", "darkgreen", "darkgrey", "darkkhaki", "darkmagenta",
  "darkolivegreen", "darkorange", "darkorchid", "darkred", "darksalmon",
  "darkseagreen", "darkslateblue", "darkslategray", "darkslategrey",
  "darkturquoise", "darkviolet", "deeppink", "deepskyblue", "dimgray",
  "dimgrey", "dodgerblue", "firebrick", "floralwhite", "forestgreen",
  "gainsboro", "ghostwhite", "gold", "goldenrod", "greenyellow",
  "honeydew", "hotpink", "indianred", "indigo", "ivory", "khaki",
  "lavender", "lavenderblush", "lawngreen", "lemonchiffon", "lightblue",
  "lightcoral", "lightcyan", "lightgoldenrodyellow", "lightgray",
  "lightgreen", "lightgrey", "lightpink", "lightsalmon", "lightseagreen",
  "lightskyblue", "lightslategray", "lightslategrey", "lightsteelblue",
  "lightyellow", "limegreen", "linen", "magenta", "mediumaquamarine",
  "mediumblue", "mediumorchid", "mediumpurple", "mediumseagreen",
  "mediumslateblue", "mediumspringgreen", "mediumturquoise",
  "mediumvioletred", "midnightblue", "mintcream", "mistyrose",
  "moccasin", "navajowhite", "oldlace", "olivedrab", "orangered",
  "orchid", "palegoldenrod", "palegreen", "paleturquoise", "palevioletred",
  "papayawhip", "peachpuff", "peru", "pink", "plum", "powderblue",
  "rosybrown", "royalblue", "saddlebrown", "salmon", "sandybrown",
  "seagreen", "seashell", "sienna", "skyblue", "slateblue", "slategray",
  "slategrey", "snow", "springgreen", "steelblue", "tan", "thistle",
  "tomato", "turquoise", "violet", "wheat", "whitesmoke", "yellowgreen",
  "transparent", "currentcolor",
]);

/* ------------------------------------------------------------------ */
/* Reserved key walker                                                  */
/* ------------------------------------------------------------------ */

function hasReservedKey(value) {
  const seen = new Set();
  const walk = (node) => {
    if (!node || typeof node !== "object" || seen.has(node)) return false;
    seen.add(node);
    for (const key of Object.keys(node)) {
      if (RESERVED.has(key)) return true;
      if (walk(node[key])) return true;
    }
    return false;
  };
  return walk(value);
}

/* ------------------------------------------------------------------ */
/* Address checking                                                     */
/* ------------------------------------------------------------------ */

const CONTROL_RE = /[\u0000-\u001f\u007f]/;

function percentDecode(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return null;
  }
}

function isPublicIPv4(parts) {
  if (parts.length !== 4 || parts.some(n => !Number.isInteger(n) || n < 0 || n > 255)) {
    return false;
  }
  const [a, b] = parts;
  if (a === 0) return false;                 // "this network"
  if (a === 10) return false;                // private
  if (a === 127) return false;               // loopback
  if (a === 169 && b === 254) return false;  // link local
  if (a === 172 && b >= 16 && b <= 31) return false; // private
  if (a === 192 && b === 168) return false;  // private
  if (a === 192 && b === 0) return false;    // IETF protocol assignments
  if (a === 192 && b === 2) return false;    // TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a === 198 && b === 51) return false;   // TEST-NET-2
  if (a === 203 && b === 0 && parts[2] === 113) return false; // TEST-NET-3
  if (a >= 224) return false;                // multicast / reserved
  return true;
}

function parseIPv4(text) {
  if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(text)) return null;
  return text.split(".").map(Number);
}

function parseIPv6(text) {
  // Returns an array of 8 groups (0..0xffff) or null; handles embedded IPv4.
  let head = text;
  let embedded = null;
  const lastColon = head.lastIndexOf(":");
  const dot = head.lastIndexOf(".");
  if (dot > lastColon) {
    const v4 = parseIPv4(head.slice(lastColon + 1));
    if (!v4) return null;
    embedded = [(v4[0] << 8) | v4[1], (v4[2] << 8) | v4[3]];
    head = head.slice(0, lastColon + 1);
  }
  const doubleColon = head.indexOf("::");
  let groups;
  if (doubleColon >= 0) {
    if (head.indexOf("::", doubleColon + 1) >= 0) return null;
    const left = doubleColon === 0 ? [] : head.slice(0, doubleColon).split(":");
    const rightStart = doubleColon + 2;
    const right = rightStart >= head.length ? [] : head.slice(rightStart).split(":");
    const need = (embedded ? 6 : 8) - left.length - right.length;
    if (need < 0) return null;
    groups = [...left, ...Array(need).fill("0"), ...right];
  } else {
    groups = head.split(":");
  }
  if (embedded) groups.push(...embedded.map(String));
  if (groups.length !== 8) return null;
  const out = [];
  for (const group of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(group)) return null;
    out.push(parseInt(group, 16));
  }
  return out;
}

function isPublicIPv6(groups) {
  const [g0, g1] = groups;
  if (groups.every(g => g === 0)) return false;                       // :: unspecified
  if (groups.slice(0, 7).every(g => g === 0) && groups[7] === 1) return false; // ::1
  // IPv4-mapped (::ffff:a.b.c.d) and IPv4-compatible embedded addresses
  if (groups.slice(0, 5).every(g => g === 0) && (groups[5] === 0xffff || groups[5] === 0)) {
    const v4 = [(groups[6] >> 8) & 255, groups[6] & 255,
      (groups[7] >> 8) & 255, groups[7] & 255];
    return isPublicIPv4(v4);
  }
  if ((g0 & 0xffc0) === 0xfe80) return false; // fe80::/10 link-local region
  if ((g0 & 0xfe00) === 0xfc00) return false; // fc00::/7 unique local
  if ((g0 & 0xff00) === 0xff00) return false; // multicast
  if (g0 === 0x2001 && g1 === 0xdb8) return false; // documentation
  if (g0 === 0x2001 && g1 === 0x0002) return false; // Teredo
  if (g0 === 0x2001 && g1 === 0x0010) return false; // ORCHID
  if (g0 === 0x2001 && g1 === 0x0020) return false; // ORCHIDv2
  if (g0 === 0x100) return false;             // 100::/64 discard
  if (g0 === 0x2002) return false;            // 6to4
  return true;
}

function isPublicHost(host) {
  if (!host) return false;
  host = host.replace(/\.$/, "").toLowerCase();
  if (host.includes(":")) {
    const groups = parseIPv6(host);
    return groups !== null && isPublicIPv6(groups);
  }
  const v4 = parseIPv4(host);
  if (v4) return isPublicIPv4(v4);
  const labels = host.split(".");
  if (labels.length < 2) return false; // single-label host
  const tld = labels[labels.length - 1];
  if (!/^[a-z][a-z0-9-]*$/.test(tld)) return false;
  const localSuffixes = new Set([
    "local", "localhost", "localdomain", "lan", "home", "internal",
    "intranet", "private", "corp", "test", "example", "invalid",
  ]);
  if (localSuffixes.has(tld)) return false;
  for (const label of labels) {
    if (!label || label.length > 63) return false;
    if (label.startsWith("-") || label.endsWith("-")) return false;
    if (!/^[a-z0-9]+(-+[a-z0-9]+)*$/.test(label)) return false;
  }
  return true;
}

export function safeEndpoint(value) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (CONTROL_RE.test(value) || value.includes("\\")) return false;
  if (value.includes("@")) return false;
  let kind;
  if (/^https:\/\//i.test(value)) kind = "absolute";
  else if (value.startsWith("/") && !value.startsWith("//")) kind = "site";
  else return false;

  const decoded = percentDecode(value);
  if (decoded === null) return false;
  if (decoded.includes("\\") || CONTROL_RE.test(decoded)) return false;
  if (decoded.includes("@")) return false;

  if (kind === "site") {
    // single leading slash already established; validate the whole path
    const pathOnly = decoded.split("#")[0].split("?")[0];
    if (pathOnly.startsWith("//")) return false;
    for (const segment of pathOnly.split("/")) {
      if (segment === "..") return false;
    }
    return true;
  }

  const pathPart = decoded.slice(8);
  const cuts = [pathPart.indexOf("/"), pathPart.indexOf("?"), pathPart.indexOf("#")]
    .filter(n => n >= 0);
  const authorityEnd = cuts.length ? Math.min(...cuts) : pathPart.length;
  const authority = pathPart.slice(0, authorityEnd);
  const pathAndRest = pathPart.slice(authorityEnd);

  const pathOnly = pathAndRest.split("#")[0].split("?")[0];
  for (const segment of pathOnly.split("/")) {
    if (segment === "..") return false;
  }
  if (pathAndRest.startsWith("//")) return false;

  if (!authority) return false;
  if (authority.startsWith("[")) {
    const close = authority.indexOf("]");
    if (close < 0) return false;
    const host = authority.slice(1, close);
    const tail = authority.slice(close + 1);
    if (tail && !/^:\d+$/.test(tail)) return false;
    return isPublicHost(host);
  }
  const hostPort = authority.split(":");
  if (hostPort.length > 2) return false;
  if (hostPort.length === 2 && !/^\d+$/.test(hostPort[1])) return false;
  return isPublicHost(hostPort[0]);
}

/* ------------------------------------------------------------------ */
/* Zoom and filter validation                                           */
/* ------------------------------------------------------------------ */

function validZoom(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 24;
}

function checkZooms(container) {
  const hasMin = "minzoom" in container;
  const hasMax = "maxzoom" in container;
  if (hasMin && !validZoom(container.minzoom)) return false;
  if (hasMax && !validZoom(container.maxzoom)) return false;
  if (hasMin && hasMax && container.minzoom > container.maxzoom) return false;
  return true;
}

function checkFilter(filter) {
  if (filter === undefined || filter === null) return true;
  if (!Array.isArray(filter) || filter.length === 0) return false;
  const stack = [[filter, 1]];
  while (stack.length) {
    const [node, depth] = stack.pop();
    if (depth > 12) return false;
    if (!Array.isArray(node) || node.length === 0) return false;
    const op = node[0];
    if (typeof op !== "string" || !FILTER_OPS.has(op)) return false;
    for (let i = 1; i < node.length; i++) {
      const child = node[i];
      if (!Array.isArray(child)) continue;
      // literal payloads and match candidate labels are plain data
      if (op === "literal" || (op === "match" && i >= 2 && i < node.length - 1)) continue;
      stack.push([child, depth + 1]);
    }
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* HTML sanitizer                                                       */
/* ------------------------------------------------------------------ */

function decodeEntities(text) {
  return text.replace(/&(#x?[0-9a-f]+|[a-z][a-z0-9]*);?/gi, (whole, name) => {
    if (name[0] === "#") {
      const code = name[1] === "x" || name[1] === "X"
        ? parseInt(name.slice(2), 16)
        : parseInt(name.slice(1), 10);
      if (!Number.isFinite(code) || code === 0 || code > 0x10ffff ||
          (code >= 0xd800 && code <= 0xdfff)) return whole;
      return String.fromCodePoint(code);
    }
    const key = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key)
      ? NAMED_ENTITIES[key]
      : whole;
  });
}

function fullyDecode(text) {
  let previous;
  let current = text;
  do {
    previous = current;
    current = decodeEntities(previous);
  } while (current !== previous);
  return current;
}

function parseAttrs(text) {
  const attrs = {};
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s>]+))?/g;
  let match;
  while ((match = re.exec(text))) {
    const name = match[1].toLowerCase();
    let value = "";
    if (match[2] !== undefined) {
      value = match[4] !== undefined ? match[4]
        : match[5] !== undefined ? match[5]
        : match[3];
    }
    if (!(name in attrs)) attrs[name] = fullyDecode(value);
  }
  return attrs;
}

function parseHtml(html) {
  const root = { type: "element", tag: "#root", attrs: {}, children: [], parent: null };
  let node = root;
  let i = 0;
  const n = html.length;
  while (i < n) {
    const next = html.indexOf("<", i);
    if (next < 0) {
      node.children.push({ type: "text", data: html.slice(i) });
      break;
    }
    if (next > i) node.children.push({ type: "text", data: html.slice(i, next) });
    if (html.startsWith("<!--", next)) {
      const end = html.indexOf("-->", next + 4);
      if (end < 0) {
        // non-standard closed comment: consume through the next angle bracket
        const bracket = html.indexOf(">", next);
        i = bracket < 0 ? n : bracket + 1;
      } else {
        i = end + 3;
      }
      continue;
    }
    if (html[next + 1] === "!" || html[next + 1] === "?") {
      const end = html.indexOf(">", next);
      i = end < 0 ? n : end + 1;
      continue;
    }
    const close = html[next + 1] === "/";
    const tagStart = close ? next + 2 : next + 1;
    const end = html.indexOf(">", tagStart);
    if (end < 0) {
      node.children.push({ type: "text", data: html.slice(next) });
      i = n;
      continue;
    }
    const raw = html.slice(tagStart, end).trim();
    const selfClose = raw.endsWith("/");
    const body = selfClose ? raw.slice(0, -1).trim() : raw;
    i = end + 1;
    const nameMatch = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(body);
    if (!nameMatch) {
      node.children.push({ type: "text", data: html.slice(next, end + 1) });
      continue;
    }
    const tag = nameMatch[0].toLowerCase();
    const attrs = parseAttrs(body.slice(nameMatch[0].length));

    if (close) {
      let target = node;
      while (target !== root && target.tag !== tag) target = target.parent;
      if (target !== root) node = target.parent;
      continue;
    }
    if (DROP_CONTAINERS.has(tag)) {
      // discard the embedded container together with its contents
      if (selfClose) {
        continue; // self-closed container has no inner content
      }
      const closeTag = "</" + tag;
      let depth = 1;
      let scan = i;
      while (scan < n && depth > 0) {
        const openAt = html.indexOf("<" + tag, scan);
        const closeAt = html.indexOf(closeTag, scan);
        if (closeAt < 0) { scan = n; break; }
        if (openAt >= 0 && openAt < closeAt) {
          depth++;
          scan = openAt + tag.length + 1;
        } else {
          depth--;
          scan = closeAt + closeTag.length;
        }
      }
      const tail = html.indexOf(">", scan - 1);
      i = tail < 0 ? n : tail + 1;
      continue;
    }
    const element = { type: "element", tag, attrs, children: [], parent: node };
    node.children.push(element);
    if (!selfClose && !VOID_TAGS.has(tag)) node = element;
  }
  return root;
}

function sanitizeStyle(value) {
  const kept = [];
  for (const declaration of value.split(";")) {
    const colon = declaration.indexOf(":");
    if (colon < 0) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const raw = declaration.slice(colon + 1).trim().toLowerCase();
    if (!/^[a-z-]+$/.test(property) || raw.length === 0) continue;
    const important = /\s*!important$/.test(raw);
    const v = raw.replace(/\s*!important$/, "").trim();
    let ok = false;
    if (property === "color" || property === "background-color") {
      ok = /^#[0-9a-f]{3}$|^#[0-9a-f]{6}$|^#[0-9a-f]{8}$/.test(v) || NAMED_COLORS.has(v);
    } else if (property === "font-weight") {
      ok = ["normal", "bold", "bolder", "lighter"].includes(v) ||
        /^(100|200|300|400|500|600|700|800|900)$/.test(v);
    } else if (property === "font-style") {
      ok = ["normal", "italic", "oblique"].includes(v);
    } else if (property === "text-decoration-line" || property === "text-decoration") {
      ok = v.split(/\s+/).every(word =>
        ["none", "underline", "overline", "line-through"].includes(word));
    }
    if (ok) kept.push(property + ": " + v + (important ? " !important" : ""));
  }
  return kept.join("; ");
}

function safeHref(value) {
  if (typeof value !== "string") return null;
  const decoded = fullyDecode(value).trim();
  if (decoded.startsWith("#")) {
    return /^#[^\s#]*$/.test(decoded) ? decoded : null;
  }
  return safeEndpoint(decoded) ? decoded : null;
}

function escapeText(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function escapeAttr(text) {
  return escapeText(text).replace(/"/g, "&quot;");
}

function serialize(node) {
  if (node.type === "text") return escapeText(fullyDecode(node.data));
  let inner = "";
  for (const child of node.children) inner += serialize(child);
  if (node.type === "element" && ALLOWED_TAGS.has(node.tag)) {
    const attrs = [];
    if (node.tag === "a") {
      const href = safeHref(node.attrs.href);
      if (href !== null) attrs.push('href="' + escapeAttr(href) + '"');
    }
    if (typeof node.attrs.title === "string") {
      attrs.push('title="' + escapeAttr(node.attrs.title) + '"');
    }
    if (typeof node.attrs.style === "string") {
      const css = sanitizeStyle(node.attrs.style);
      if (css) attrs.push('style="' + escapeAttr(css) + '"');
    }
    const attrText = attrs.length ? " " + attrs.join(" ") : "";
    if (VOID_TAGS.has(node.tag)) return "<" + node.tag + attrText + ">";
    return "<" + node.tag + attrText + ">" + inner + "</" + node.tag + ">";
  }
  return inner; // disallowed elements are unwrapped
}

export function sanitizeHtml(html) {
  if (typeof html !== "string") return html;
  return serialize(parseHtml(html));
}

/* ------------------------------------------------------------------ */
/* Style cleaning                                                       */
/* ------------------------------------------------------------------ */

function validSource(source) {
  if (!source || typeof source !== "object" || Array.isArray(source)) return false;
  if (!["vector", "raster", "raster-dem"].includes(source.type)) return false;
  const hasUrl = "url" in source;
  const hasTiles = "tiles" in source;
  if (!hasUrl && !hasTiles) return false;
  if (hasUrl && !safeEndpoint(source.url)) return false;
  if (hasTiles) {
    if (!Array.isArray(source.tiles) || source.tiles.length === 0) return false;
    if (!source.tiles.every(tile => typeof tile === "string" && safeEndpoint(tile))) return false;
  }
  return true;
}

function validSprite(sprite) {
  if (typeof sprite === "string") return safeEndpoint(sprite);
  if (!Array.isArray(sprite) || sprite.length === 0) return false;
  const ids = new Set();
  for (const item of sprite) {
    if (!item || typeof item !== "object" ||
        typeof item.id !== "string" || item.id.length === 0 ||
        typeof item.url !== "string" || !safeEndpoint(item.url)) return false;
    if (ids.has(item.id)) return false;
    ids.add(item.id);
  }
  return true;
}

export function cleanStyle(input) {
  const id = input && typeof input === "object" && !Array.isArray(input) &&
    typeof input.id === "string" ? input.id : null;
  const reject = reasons => ({
    id, accepted: false, reasons: [...new Set(reasons)].sort(),
  });

  if (!input || typeof input !== "object" || Array.isArray(input) ||
      input.version !== 8 || !input.sources || typeof input.sources !== "object" ||
      Array.isArray(input.sources) || !Array.isArray(input.layers)) {
    return reject(["shape"]);
  }

  const reasons = [];
  if (hasReservedKey(input)) reasons.push("reserved-key");

  for (const [key, source] of Object.entries(input.sources)) {
    if (RESERVED.has(key) || !validSource(source)) reasons.push("tile-url");
  }

  if ("sprite" in input && input.sprite !== undefined && !validSprite(input.sprite)) {
    reasons.push("sprite-url");
  }
  if ("glyphs" in input && input.glyphs !== undefined &&
      (typeof input.glyphs !== "string" || !safeEndpoint(input.glyphs))) {
    reasons.push("glyphs-url");
  }

  if (!checkZooms(input)) reasons.push("zoom");

  const layerIds = new Set();
  for (const layer of input.layers) {
    const wellFormed = layer && typeof layer === "object" && !Array.isArray(layer) &&
      typeof layer.id === "string" && layer.id.length > 0 &&
      typeof layer.type === "string" && !RESERVED.has(layer.id) &&
      !layerIds.has(layer.id);
    if (!wellFormed) {
      reasons.push("shape");
      if (layer && typeof layer === "object" && !Array.isArray(layer) &&
          typeof layer.id === "string" && layer.id.length > 0) {
        layerIds.add(layer.id);
      }
    } else {
      layerIds.add(layer.id);
    }
    if (layer && typeof layer === "object" && !Array.isArray(layer)) {
      if (!checkZooms(layer)) reasons.push("zoom");
      if ("filter" in layer && !checkFilter(layer.filter)) reasons.push("filter");
      const hasSource = "source" in layer;
      if (layer.type === "background") continue;
      if (!hasSource || typeof layer.source !== "string" ||
          RESERVED.has(layer.source) ||
          !Object.prototype.hasOwnProperty.call(input.sources, layer.source)) {
        reasons.push("layer-source");
      }
    }
  }

  if (reasons.length) return reject(reasons);

  const style = structuredClone(input);
  for (const source of Object.values(style.sources)) {
    if (source && typeof source.attribution === "string") {
      source.attribution = sanitizeHtml(source.attribution);
    }
  }
  for (const layer of style.layers) {
    if (typeof layer.popup === "string") layer.popup = sanitizeHtml(layer.popup);
  }
  return { id, accepted: true, reasons: [], style };
}
