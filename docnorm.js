// 白名单文档合规规范化。
const KEEP_TAGS = new Set(["p", "a", "span", "ul", "li", "code", "svg", "path", "rect", "circle"]);
const VOID_TAGS = new Set(["path", "rect", "circle"]);
const DROP_TREE = new Set([
  "script", "style", "iframe", "object", "embed", "template", "noscript", "textarea",
  "title", "xmp", "form", "input", "button", "select", "math", "meta", "link", "base",
]);
const EMPTY_DROP = new Set(["input", "meta", "link", "base"]);
const GLOBAL_ATTRS = new Set(["class", "title", "lang", "dir"]);
const TAG_ATTRS = {
  a: new Set(["href", "rel", "target"]),
  svg: new Set(["viewbox", "width", "height"]),
  path: new Set(["d", "fill", "stroke", "stroke-width"]),
  rect: new Set(["x", "y", "width", "height", "rx", "ry", "fill", "stroke"]),
  circle: new Set(["cx", "cy", "r", "fill", "stroke"]),
};
const STYLE_PROPS = new Set([
  "color", "background-color", "font-weight", "font-style", "text-align",
  "text-decoration", "margin", "padding", "border", "width", "height", "display",
  "fill", "stroke",
]);
const STYLE_BANNED = /url\(|expression|javascript|vbscript|behavior|binding|@import/i;
const BAD_SCHEME = /^(?:javascript|vbscript|data|file)\s*:/i;
export const MAX_DEPTH = 128;

const TAG = /<(\/?)([A-Za-z][-A-Za-z0-9_:.]*)((?:\s+[-A-Za-z0-9_:.]+\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*(\/?)>/g;
const ATTR = /([-A-Za-z0-9_:.]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;

function escapeText(text) {
  return text.replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function escapeAttr(text) {
  return text.replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

// 逐处清理注释，直到文档里不再出现。
function stripComments(src) {
  let text = src;
  for (;;) {
    const open = text.indexOf("<!--");
    if (open < 0) break;
    const close = text.indexOf("-->", open + 4);
    if (close < 0) {
      text = text.slice(0, open);
      break;
    }
    text = text.slice(0, open) + text.slice(close + 3);
  }
  return text;
}

export function safeUrl(raw) {
  const value = raw.replace(/[\u0000- \u007f]/g, "");
  if (value === "") return null;
  if (BAD_SCHEME.test(value)) return null;
  if (value.startsWith("//")) return null;
  return value;
}

export function filterStyle(raw) {
  const kept = [];
  for (const part of raw.split(";")) {
    const at = part.indexOf(":");
    if (at < 0) continue;
    const prop = part.slice(0, at).trim().toLowerCase();
    const value = part.slice(at + 1).trim().replace(/[ \t\r\n\f]+/g, " ");
    if (!STYLE_PROPS.has(prop) || value === "") continue;
    if (STYLE_BANNED.test(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join("; ");
}

export function normalizeDoc(src) {
  const text = stripComments(src);
  const out = [];
  const stack = [];
  let droppedTags = 0;
  let droppedAttrs = 0;
  let maxDepth = 0;
  let depth = 0;
  let skip = null;
  let cursor = 0;

  const pushText = (chunk) => {
    if (chunk === "" || skip) return;
    out.push(escapeText(chunk));
  };

  const renderAttrs = (tag, raw) => {
    const table = new Map();
    ATTR.lastIndex = 0;
    let m = ATTR.exec(raw);
    while (m) {
      const name = m[1].toLowerCase();
      table.set(name, m[2] !== undefined ? m[2] : m[3]);
      m = ATTR.exec(raw);
    }
    let rendered = "";
    for (const [name, original] of table) {
      const allowed = GLOBAL_ATTRS.has(name) || name === "style"
        || (TAG_ATTRS[tag] !== undefined && TAG_ATTRS[tag].has(name));
      if (!allowed || name.startsWith("on")) {
        droppedAttrs += 1;
        continue;
      }
      let value = original;
      if (name === "href" || name === "src") {
        const safe = safeUrl(value);
        if (safe === null) {
          droppedAttrs += 1;
          continue;
        }
        value = safe;
      } else if (name === "style") {
        const style = filterStyle(value);
        if (style === "") {
          droppedAttrs += 1;
          continue;
        }
        value = style;
      } else if (name === "target") {
        if (value !== "_blank" && value !== "_self") {
          droppedAttrs += 1;
          continue;
        }
      }
      rendered += ` ${name}="${escapeAttr(value)}"`;
    }
    return rendered;
  };

  const openTag = (name, raw, selfClosed) => {
    if (skip) {
      if (name === skip.name && !EMPTY_DROP.has(name) && !selfClosed) skip.depth += 1;
      return;
    }
    if (DROP_TREE.has(name)) {
      droppedTags += 1;
      if (!EMPTY_DROP.has(name) && !selfClosed) skip = { name, depth: 1 };
      return;
    }
    if (!KEEP_TAGS.has(name)) {
      droppedTags += 1;
      if (!selfClosed) stack.push({ name, emitted: false });
      return;
    }
    const rendered = renderAttrs(name, raw);
    if (VOID_TAGS.has(name)) {
      out.push(`<${name}${rendered}/>`);
      return;
    }
    out.push(`<${name}${rendered}>`);
    if (selfClosed) {
      out.push(`</${name}>`);
      return;
    }
    stack.push({ name, emitted: true });
    depth += 1;
    if (depth > maxDepth) maxDepth = depth;
  };

  const closeTag = (name) => {
    if (skip) {
      if (name === skip.name) {
        skip.depth -= 1;
        if (skip.depth <= 0) skip = null;
      }
      return;
    }
    let at = -1;
    for (let k = stack.length - 1; k >= 0; k -= 1) {
      if (stack[k].name === name) {
        at = k;
        break;
      }
    }
    if (at < 0) return;
    while (stack.length > at) {
      const entry = stack.pop();
      if (entry.emitted) {
        out.push(`</${entry.name}>`);
        depth -= 1;
      }
    }
  };

  TAG.lastIndex = 0;
  let hit = TAG.exec(text);
  while (hit) {
    pushText(text.slice(cursor, hit.index));
    cursor = hit.index + hit[0].length;
    const name = hit[2].toLowerCase();
    if (hit[1] === "/") closeTag(name);
    else openTag(name, hit[3] || "", hit[4] === "/");
    hit = TAG.exec(text);
  }
  pushText(text.slice(cursor));

  while (stack.length > 0) {
    const entry = stack.pop();
    if (entry.emitted) out.push(`</${entry.name}>`);
  }
  return { html: out.join(""), droppedTags, droppedAttrs, maxDepth };
}
