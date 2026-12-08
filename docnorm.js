// 白名单文档合规规范化：线性单遍扫描 + 显式标签分词，支持无引号属性、
// 不完整标签、实体编码协议、重复属性首次保留与 128 层深度上限。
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
const STYLE_BANNED = /url|expression|javascript|vbscript|behavior|binding|import/i;
const STYLE_VALUE = /^[-#A-Za-z0-9 .,%/]+$/;
export const MAX_DEPTH = 128;

// 常用 HTML 命名实体（解码用于 href/src 协议检查）。
const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", iexcl: "¡",
  cent: "¢", pound: "£", curren: "¤", yen: "¥", brvbar: "¦", sect: "§",
  uml: "¨", copy: "©", ordf: "ª", ordm: "º", laquo: "«", not: "¬", shy: "­", reg: "®",
  macr: "¯", deg: "°", plusmn: "±", sup2: "²", sup3: "³", acute: "´",
  micro: "µ", para: "¶", middot: "·", cedil: "¸", sup1: "¹",
  raquo: "»", frac14: "¼", frac12: "½", frac34: "¾", lsquo: "‘", rsquo: "’",
  ldquo: "“", rdquo: "”", dagger: "†", Dagger: "‡", bull: "•", hellip: "…",
  prime: "′", lArr: "←", uarr: "↑", rarr: "→", darr: "↓", harr: "↔",
  ndash: "–", mdash: "—", tilde: "˜", trade: "™", times: "×",
  divide: "÷", minus: "−", loz: "◊", spades: "♠", clubs: "♣", hearts: "♥",
  diams: "♦",
};

function isWsCode(c) {
  return c === 32 || c === 9 || c === 10 || c === 11 || c === 12 || c === 13;
}
function isNameStartCode(c) {
  return (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
}
function isNameCharCode(c) {
  return isNameStartCode(c) || (c >= 48 && c <= 57) || c === 45 || c === 95 || c === 58 || c === 46;
}
function isHexCode(c) {
  return (c >= 48 && c <= 57) || (c >= 65 && c <= 70) || (c >= 97 && c <= 102);
}

// 返回 s[i] 处起始的实体引用长度（含可选分号），非实体返回 0。
function entityLength(s, i) {
  if (s[i] !== "&") return 0;
  const n = s.length;
  let j = i + 1;
  if (s[j] === "#") {
    j += 1;
    let hex = false;
    if (s[j] === "x" || s[j] === "X") {
      hex = true;
      j += 1;
    }
    const digitsStart = j;
    if (hex) while (j < n && isHexCode(s.charCodeAt(j))) j += 1;
    else while (j < n && s.charCodeAt(j) >= 48 && s.charCodeAt(j) <= 57) j += 1;
    if (j === digitsStart) return 0;
    if (s[j] === ";") j += 1;
    return j - i;
  }
  const nameStart = j;
  while (j < n && (isNameStartCode(s.charCodeAt(j)) || (s.charCodeAt(j) >= 48 && s.charCodeAt(j) <= 57))) j += 1;
  if (j === nameStart || s[j] !== ";") return 0;
  return j + 1 - i;
}

// 实体感知转义：已存在的合法实体原样保留，保证二次规范化幂等。
function escapeText(text) {
  let out = "";
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (c === "&") {
      const len = entityLength(text, i);
      if (len > 0) {
        out += text.slice(i, i + len);
        i += len - 1;
        continue;
      }
      out += "&amp;";
    } else if (c === "<") out += "&lt;";
    else if (c === ">") out += "&gt;";
    else out += c;
  }
  return out;
}

function escapeAttr(text) {
  let out = "";
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (c === "&") {
      const len = entityLength(text, i);
      if (len > 0) {
        out += text.slice(i, i + len);
        i += len - 1;
        continue;
      }
      out += "&amp;";
    } else if (c === "<") out += "&lt;";
    else if (c === ">") out += "&gt;";
    else if (c === '"') out += "&quot;";
    else if (c === "'") out += "&#39;";
    else out += c;
  }
  return out;
}

// 解码命名实体与十进制/十六进制数字实体（缺分号同样解码）。
export function decodeEntities(raw) {
  let out = "";
  const n = raw.length;
  for (let i = 0; i < n; i += 1) {
    if (raw[i] !== "&") {
      out += raw[i];
      continue;
    }
    let j = i + 1;
    if (raw[j] === "#") {
      j += 1;
      let hex = false;
      if (raw[j] === "x" || raw[j] === "X") {
        hex = true;
        j += 1;
      }
      const digitsStart = j;
      if (hex) while (j < n && isHexCode(raw.charCodeAt(j))) j += 1;
      else while (j < n && raw.charCodeAt(j) >= 48 && raw.charCodeAt(j) <= 57) j += 1;
      if (j > digitsStart) {
        const code = Number.parseInt(raw.slice(digitsStart, j), hex ? 16 : 10);
        try {
          out += String.fromCodePoint(code);
        } catch {
          out += "�";
        }
        if (raw[j] === ";") j += 1;
        i = j - 1;
        continue;
      }
    }
    const nameStart = i + 1;
    let k = nameStart;
    while (k < n && (isNameStartCode(raw.charCodeAt(k)) || (raw.charCodeAt(k) >= 48 && raw.charCodeAt(k) <= 57))) k += 1;
    if (k < n && raw[k] === ";") {
      const name = raw.slice(nameStart, k);
      const repl = Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, name)
        ? NAMED_ENTITIES[name]
        : NAMED_ENTITIES[name.toLowerCase()];
      if (repl !== undefined) {
        out += repl;
        i = k;
        continue;
      }
    }
    out += "&";
  }
  return out;
}

export function safeUrl(raw) {
  // 先解码实体，再去掉码位 <= 0x20 与 0x7f 的字符（含空格/控制符）。
  const value = decodeEntities(raw).replace(/[\u0000- \u007F]/g, "");
  if (value === "") return null;
  if (/^https?:\/\//i.test(value)) return value;
  // 任何带 scheme 的地址（javascript:、data:、file:、vbscript: 等）一律拒绝。
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(value)) return null;
  if (value.startsWith("//")) return null; // 协议相对 URL
  return value; // 相对路径/片段
}

// 线性移除 /* ... */ CSS 注释；未闭合的注释视为到串尾。
function stripCssComments(s) {
  let out = "";
  let i = 0;
  const n = s.length;
  while (i < n) {
    if (s[i] === "/" && s[i + 1] === "*") {
      const end = s.indexOf("*/", i + 2);
      i = end < 0 ? n : end + 2;
    } else {
      out += s[i];
      i += 1;
    }
  }
  return out;
}

// 解码 CSS 的 \<hex> 转义（最多 6 位十六进制，可选吞掉一个空白终止符）。
function decodeCssEscapes(s) {
  let out = "";
  const n = s.length;
  for (let i = 0; i < n; i += 1) {
    if (s[i] === "\\" && i + 1 < n && isHexCode(s.charCodeAt(i + 1))) {
      let j = i + 1;
      let hex = "";
      while (j < n && hex.length < 6 && isHexCode(s.charCodeAt(j))) {
        hex += s[j];
        j += 1;
      }
      try {
        out += String.fromCodePoint(Number.parseInt(hex, 16));
      } catch {
        out += "�";
      }
      if (j < n && isWsCode(s.charCodeAt(j))) j += 1;
      i = j - 1;
    } else {
      out += s[i];
    }
  }
  return out;
}

export function filterStyle(raw) {
  const text = decodeCssEscapes(stripCssComments(raw));
  const kept = [];
  for (const part of text.split(";")) {
    const at = part.indexOf(":");
    if (at < 0) continue;
    const prop = part.slice(0, at).trim().toLowerCase();
    const value = part.slice(at + 1).trim().replace(/[ \t\r\n\f]+/g, " ");
    if (!STYLE_PROPS.has(prop) || value === "") continue;
    if (!STYLE_VALUE.test(value) || STYLE_BANNED.test(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join("; ");
}

// 从 '<' 位置解析一个标签；无法构成标签时返回 null（调用方按文本处理）。
// 返回 end 为标签结束 '>' 之后的位置（不完整标签时为串尾）。
function parseTag(s, start) {
  const n = s.length;
  let i = start + 1;
  let closing = false;
  if (i < n && s[i] === "/") {
    closing = true;
    i += 1;
  }
  if (i >= n || !isNameStartCode(s.charCodeAt(i))) return null;
  const nameStart = i;
  while (i < n && isNameCharCode(s.charCodeAt(i))) i += 1;
  const name = s.slice(nameStart, i).toLowerCase();
  const attrs = [];
  let selfClosed = false;

  while (i < n) {
    while (i < n && isWsCode(s.charCodeAt(i))) i += 1;
    if (i >= n) break; // 不完整标签：到串尾结束
    const c = s[i];
    if (c === ">") {
      i += 1;
      break;
    }
    if (c === "/") {
      if (s[i + 1] === ">") {
        selfClosed = true;
        i += 2;
        break;
      }
      i += 1;
      continue;
    }
    if (c === "<") {
      // 标签内部出现的异常 '<'（如畸形注释碎片）： recovery 为一个垃圾属性。
      const gs = i;
      while (i < n && !isWsCode(s.charCodeAt(i)) && s[i] !== ">") i += 1;
      attrs.push({ name: s.slice(gs, i).toLowerCase(), value: null });
      continue;
    }
    const attrStart = i;
    while (i < n && isNameCharCode(s.charCodeAt(i))) i += 1;
    if (i === attrStart) {
      attrs.push({ name: s[i], value: null });
      i += 1;
      continue;
    }
    const attrName = s.slice(attrStart, i).toLowerCase();
    let j = i;
    while (j < n && isWsCode(s.charCodeAt(j))) j += 1;
    let value = null;
    if (s[j] === "=") {
      j += 1;
      while (j < n && isWsCode(s.charCodeAt(j))) j += 1;
      if (s[j] === '"' || s[j] === "'") {
        const quote = s[j];
        j += 1;
        const valueStart = j;
        while (j < n && s[j] !== quote) j += 1;
        if (j >= n) {
          value = s.slice(valueStart, n); // 未闭合引号：剩余全部作为属性值
          j = n;
        } else {
          value = s.slice(valueStart, j);
          j += 1; // 跳过闭合引号
        }
      } else {
        const valueStart = j;
        while (j < n && !isWsCode(s.charCodeAt(j)) && s[j] !== ">") j += 1;
        value = s.slice(valueStart, j);
      }
      i = j;
    } else {
      i = j; // 布尔属性（无 = 值）
    }
    attrs.push({ name: attrName, value });
  }
  return { end: i, closing, name, selfClosed, attrs };
}

export function normalizeDoc(src) {
  const text = typeof src === "string" ? src : String(src);
  const out = [];
  const stack = [];
  let droppedTags = 0;
  let droppedAttrs = 0;
  let maxDepth = 0;
  let depth = 0;
  let skip = null;
  let pos = 0;
  const n = text.length;

  const pushText = (chunk) => {
    if (chunk === "" || skip) return;
    out.push(escapeText(chunk));
  };

  const renderAttrs = (tag, attrs) => {
    const seen = new Set();
    let rendered = "";
    for (const attr of attrs) {
      const name = attr.name;
      // 同名属性只保留首次出现；后续重复项计为丢弃。
      if (seen.has(name)) {
        droppedAttrs += 1;
        continue;
      }
      seen.add(name);
      const allowed = GLOBAL_ATTRS.has(name) || name === "style"
        || (TAG_ATTRS[tag] !== undefined && TAG_ATTRS[tag].has(name));
      if (!allowed || name.startsWith("on")) {
        droppedAttrs += 1;
        continue;
      }
      let value = attr.value === null ? "" : attr.value;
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
      }
      rendered += ` ${name}="${escapeAttr(value)}"`;
    }
    return rendered;
  };

  const openTag = (tag) => {
    const { name, attrs, selfClosed } = tag;
    if (skip) {
      if (name === skip.name && !selfClosed) skip.depth += 1;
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
    // 超过 128 层的更深嵌套只展平标签外壳，文本与外层节点保留。
    if (depth >= MAX_DEPTH) {
      droppedTags += 1;
      if (!selfClosed) stack.push({ name, emitted: false });
      return;
    }
    const rendered = renderAttrs(name, attrs);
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

  while (pos < n) {
    const lt = text.indexOf("<", pos);
    if (lt < 0) {
      pushText(text.slice(pos));
      break;
    }
    pushText(text.slice(pos, lt));
    // HTML 注释整块移除（含未闭合到串尾的情况）。
    if (text.startsWith("<!--", lt)) {
      const close = text.indexOf("-->", lt + 4);
      pos = close < 0 ? n : close + 3;
      continue;
    }
    const tag = parseTag(text, lt);
    if (!tag) {
      pushText("<");
      pos = lt + 1;
      continue;
    }
    pos = tag.end;
    if (tag.closing) closeTag(tag.name);
    else openTag(tag);
  }

  // 未闭合标签按栈逆序补齐（不做 HTML 隐式闭合）。
  while (stack.length > 0) {
    const entry = stack.pop();
    if (entry.emitted) out.push(`</${entry.name}>`);
  }

  return { html: out.join(""), droppedTags, droppedAttrs, maxDepth };
}
