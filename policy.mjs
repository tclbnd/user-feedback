export const idPattern = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
export const RESERVED_KEYS = ["__proto__", "constructor", "prototype"];

export const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const object = (value) => record(value) ? value : {};
export const list = (value) => Array.isArray(value) ? value : [];

export function isReservedKey(name) {
  return name === "__proto__" || name === "constructor" || name === "prototype";
}

// 递归移除原型保留键，每移除一个自有键计数一次。
export function scrubKeys(value, count) {
  if (Array.isArray(value)) {
    for (const item of value) scrubKeys(item, count);
    return;
  }
  if (!record(value)) return;
  for (const name of RESERVED_KEYS) {
    if (Object.hasOwn(value, name)) {
      delete value[name];
      count.removed_keys++;
    }
  }
  for (const key of Object.keys(value)) scrubKeys(value[key], count);
}

function hasDotSegment(p) {
  const head = p.split(/[?#]/, 1)[0];
  for (const segment of head.split("/")) {
    let decoded = segment;
    try { decoded = decodeURIComponent(segment); } catch { /* 保留原字面量 */ }
    if (decoded === "." || decoded === "..") return true;
  }
  return false;
}

function isPrivateV4(ip) {
  const parts = ip.split(".").map(Number);
  if (parts.some((n) => Number.isNaN(n) || n > 255)) return false;
  const [a, b] = parts;
  if (a === 0 || a === 10 || a === 127) return true;            // 本网段/私网/回环
  if (a === 169 && b === 254) return true;                      // 链路本地（含元数据地址）
  if (a === 172 && b >= 16 && b <= 31) return true;             // 私网
  if (a === 192 && b === 168) return true;                      // 私网
  if (a >= 224) return true;                                    // 组播与保留地址
  return false;
}

function isInternalHost(hostname) {
  const host = hostname.toLowerCase();
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  if (host.includes(":")) {
    const addr = host.split("%", 1)[0];
    if (addr === "::1" || addr === "::") return true;
    if (/^f[cd]/.test(addr)) return true;                       // fc00::/7 唯一本地地址
    if (/^fe[89ab]/.test(addr)) return true;                    // fe80::/10 链路本地
    const mapped = /::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/.exec(addr);
    if (mapped) return isPrivateV4(mapped[1]);
    return false;
  }
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return isPrivateV4(host);
  return false;
}

// 元数据地址：明确的公开 HTTPS；cover 额外接受站内相对路径。
export function safeUrl(value, relative = false) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (/[\u0000- \u007f\\]/.test(value)) return false;      // 控制字符、空白、反斜杠
  if (value.startsWith("/")) {
    if (!relative || value.startsWith("//")) return false;      // 协议相对地址有歧义
    return !hasDotSegment(value);
  }
  let url;
  try { url = new URL(value); } catch { return false; }
  if (url.protocol !== "https:") return false;
  if (url.username !== "" || url.password !== "") return false; // 不得携带账号信息
  if (isInternalHost(url.hostname)) return false;               // 内部网络目的地
  if (hasDotSegment(url.pathname)) return false;                // 歧义路径
  return true;
}

// 正文链接：公开 HTTPS、无歧义相对路径、页内锚点。
export function safeHref(value) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (/[\u0000- \u007f\\]/.test(value)) return false;
  if (value.startsWith("#")) return value.length > 1;
  return safeUrl(value, true);
}

// 正文图片：公开 HTTPS 或站内相对路径。
export function safeMedia(value) {
  if (typeof value !== "string" || value.length === 0) return false;
  if (value.startsWith("#")) return false;
  return safeUrl(value, true);
}

const NAMED_COLORS = new Set([
  "black","silver","gray","white","maroon","red","purple","fuchsia","green","lime",
  "olive","yellow","navy","blue","teal","aqua","orange","aliceblue","antiquewhite",
  "aquamarine","azure","beige","bisque","blanchedalmond","blueviolet","brown",
  "burlywood","cadetblue","chartreuse","chocolate","coral","cornflowerblue",
  "cornsilk","crimson","cyan","darkblue","darkcyan","darkgoldenrod","darkgray",
  "darkgreen","darkgrey","darkkhaki","darkmagenta","darkolivegreen","darkorange",
  "darkorchid","darkred","darksalmon","darkseagreen","darkslateblue","darkslategray",
  "darkslategrey","darkturquoise","darkviolet","deeppink","deepskyblue","dimgray",
  "dimgrey","dodgerblue","firebrick","floralwhite","forestgreen","gainsboro",
  "ghostwhite","gold","goldenrod","grey","greenyellow","honeydew","hotpink",
  "indianred","indigo","ivory","khaki","lavender","lavenderblush","lawngreen",
  "lemonchiffon","lightblue","lightcoral","lightcyan","lightgoldenrodyellow",
  "lightgray","lightgreen","lightgrey","lightpink","lightsalmon","lightseagreen",
  "lightskyblue","lightslategray","lightslategrey","lightsteelblue","lightyellow",
  "limegreen","linen","magenta","mediumaquamarine","mediumblue","mediumorchid",
  "mediumpurple","mediumseagreen","mediumslateblue","mediumspringgreen",
  "mediumturquoise","mediumvioletred","midnightblue","mintcream","mistyrose",
  "moccasin","navajowhite","oldlace","olivedrab","orangered","orchid","palegoldenrod",
  "palegreen","paleturquoise","palevioletred","papayawhip","peachpuff","peru","pink",
  "plum","powderblue","rebeccapurple","rosybrown","royalblue","saddlebrown","salmon",
  "sandybrown","seagreen","seashell","sienna","skyblue","slateblue","slategray",
  "slategrey","snow","springgreen","steelblue","tan","thistle","tomato","turquoise",
  "violet","wheat","whitesmoke","yellowgreen","transparent","currentcolor",
]);

function validColor(value) {
  if (/^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(value)) return true;
  if (/^rgba?\([0-9.,%\s]+\)$/.test(value)) return true;
  return NAMED_COLORS.has(value.toLowerCase());
}

// 行内样式只保留静态颜色、对齐、字重，按 属性: 值 序列化。
export function cleanStyle(input) {
  if (typeof input !== "string") return "";
  if (/[<>]|\/\*|\*\//.test(input)) return "";
  const kept = new Map();
  for (const declaration of input.split(";")) {
    const at = declaration.indexOf(":");
    if (at === -1) continue;
    const prop = declaration.slice(0, at).trim().toLowerCase();
    const value = declaration.slice(at + 1).trim().toLowerCase();
    if (!prop || !value || /[\\"]/.test(value)) continue;
    let ok = false;
    if (prop === "color" || prop === "background-color") ok = validColor(value);
    else if (prop === "text-align") ok = /^(left|right|center|justify)$/.test(value);
    else if (prop === "font-weight") ok = /^(?:normal|bold|[1-9]00)$/.test(value);
    if (ok) kept.set(prop, value);
  }
  return [...kept].map((pair) => pair[0] + ": " + pair[1]).join("; ");
}

const VOID_TAGS = new Set(["br","hr","img","input","meta","link","source","area","base","col","embed","param","track","wbr"]);
const ACTIVE_TAGS = new Set([
  "script","style","iframe","object","applet","embed","form","button","select","textarea",
  "option","optgroup","template","noscript","svg","math","title","head","link","meta","base","input",
]);
const ALLOWED_TAGS = new Set([
  "p","br","hr","h1","h2","h3","h4","h5","h6","ul","ol","li","blockquote","pre","code",
  "a","img","strong","b","em","i","div","span","figure","figcaption","small","sub","sup",
  "del","ins","mark","dl","dt","dd",
]);
const BLOCK_TAGS = new Set([
  "p","div","blockquote","pre","ul","ol","li","h1","h2","h3","h4","h5","h6","figure",
  "figcaption","hr","dl","dt","dd",
]);

function escapeMarkup(text, quote) {
  let out = text.replace(/&(?!(?:#[0-9]+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);)/g, "&amp;");
  out = out.replace(/</g, "&lt;").replace(/>/g, "&gt;");
  if (quote) out = out.replace(/"/g, "&quot;");
  return out;
}

function parseAttributes(raw) {
  const attrs = [];
  let i = 0;
  while (i < raw.length) {
    while (i < raw.length && /\s/.test(raw[i])) i++;
    if (i >= raw.length) break;
    const start = i;
    while (i < raw.length && /[^\s=/>]/.test(raw[i])) i++;
    const name = raw.slice(start, i).toLowerCase();
    let value = "";
    while (i < raw.length && /\s/.test(raw[i])) i++;
    if (raw[i] === "=") {
      i++;
      while (i < raw.length && /\s/.test(raw[i])) i++;
      const q = raw[i];
      if (q === '"' || q === "'") {
        i++;
        const vStart = i;
        while (i < raw.length && raw[i] !== q) i++;
        value = raw.slice(vStart, i);
        if (i < raw.length) i++;
      } else {
        const vStart = i;
        while (i < raw.length && /[^\s>]/.test(raw[i])) i++;
        value = raw.slice(vStart, i);
      }
    }
    if (name) attrs.push([name, value]);
  }
  return attrs;
}

function sanitizeAttributes(tag, attrs) {
  const out = [];
  const style = attrs.find((pair) => pair[0] === "style");
  if (tag === "a") {
    const href = attrs.find((pair) => pair[0] === "href");
    if (href && safeHref(href[1])) out.push(["href", href[1]]);
  } else if (tag === "img") {
    const src = attrs.find((pair) => pair[0] === "src");
    if (src && safeMedia(src[1])) out.push(["src", src[1]]);
    const alt = attrs.find((pair) => pair[0] === "alt");
    if (alt) out.push(["alt", alt[1]]);
  }
  if (style) {
    const css = cleanStyle(style[1]);
    if (css) out.push(["style", css]);
  }
  return out;
}

function serialize(node) {
  if (node.nodeType === "text") return escapeMarkup(node.text, false);
  if (node.tag === "#root") return node.children.map(serialize).join("");
  if (!ALLOWED_TAGS.has(node.tag)) return node.children.map(serialize).join("");
  const attrs = sanitizeAttributes(node.tag, node.attrs);
  const attrText = attrs.map((pair) => " " + pair[0] + '="' + escapeMarkup(pair[1], true) + '"').join("");
  if (VOID_TAGS.has(node.tag)) return "<" + node.tag + attrText + ">";
  return "<" + node.tag + attrText + ">" + node.children.map(serialize).join("") + "</" + node.tag + ">";
}

export function cleanHtml(input) {
  if (typeof input !== "string") return "";
  const root = { nodeType: "root", tag: "#root", children: [] };
  const stack = [root];
  const top = () => stack[stack.length - 1];
  let skip = null;
  let i = 0;
  const n = input.length;

  function pushText(text) {
    if (!text || skip) return;
    const parent = top();
    const last = parent.children[parent.children.length - 1];
    if (last && last.nodeType === "text") last.text += text;
    else parent.children.push({ nodeType: "text", text });
  }

  while (i < n) {
    if (input.startsWith("<!--", i)) {
      const close = input.indexOf("-->", i + 4);
      const bogus = input.indexOf("--!>", i + 4);
      let end = -1;
      if (close === -1) end = bogus;
      else if (bogus === -1) end = close;
      else end = Math.min(close, bogus);
      if (end === -1) break;
      i = end + (input.startsWith("--!>", end) ? 4 : 3);
      continue;
    }
    if (input.startsWith("<![CDATA[", i)) {
      const end = input.indexOf("]]>", i + 9);
      if (end === -1) { pushText(input.slice(i)); break; }
      pushText(input.slice(i + 9, end));
      i = end + 3;
      continue;
    }
    if (input.startsWith("<![", i)) {
      const end = input.indexOf(">", i + 3); // 其他声明（如 DOCTYPE）整体剔除
      if (end === -1) break;
      i = end + 1;
      continue;
    }
    if (input[i] === "<" && /[a-zA-Z/]/.test(input[i + 1] || "")) {
      const closeTag = input[i + 1] === "/";
      const nameStart = closeTag ? i + 2 : i + 1;
      let j = nameStart;
      while (j < n && /[a-zA-Z0-9]/.test(input[j])) j++;
      const tag = input.slice(nameStart, j).toLowerCase();
      let k = j;
      while (k < n && input[k] !== ">") {
        if (input[k] === '"' || input[k] === "'") {
          const q = input[k++];
          while (k < n && input[k] !== q) k++;
        }
        k++;
      }
      if (k >= n) { pushText(input.slice(i)); break; }
      const rawAttrs = input.slice(j, k);
      const selfClosing = /\/\s*$/.test(rawAttrs);
      i = k + 1;
      if (!tag) continue;

      if (skip) {
        if (tag === skip.tag && !VOID_TAGS.has(tag)) {
          if (closeTag && skip.depth === 1) skip = null;
          else if (closeTag) skip.depth--;
          else if (!closeTag && !selfClosing) skip.depth++;
        }
        continue;
      }
      if (ACTIVE_TAGS.has(tag)) {
        if (!closeTag && !selfClosing && !VOID_TAGS.has(tag)) skip = { tag, depth: 1 };
        continue;
      }
      if (closeTag) {
        if (BLOCK_TAGS.has(tag) || tag === "li") {
          for (let s = stack.length - 1; s >= 1; s--) {
            if (stack[s].tag === tag) { stack.length = s; break; }
          }
        }
        continue;
      }
      if (!ALLOWED_TAGS.has(tag)) continue; // 未知标签：保留内部内容
      if (tag === "a" && stack.some((node) => node.tag === "a")) continue;
      if (tag === "li") {
        for (let s = stack.length - 1; s >= 1; s--) {
          if (stack[s].tag === "li") { stack.length = s; break; }
        }
      }
      if (BLOCK_TAGS.has(tag)) {
        for (let s = stack.length - 1; s >= 1; s--) {
          if (stack[s].tag === "p") stack.length = s;
          else break;
        }
      }
      if (tag === "p") { // p 不能互相嵌套
        for (let s = stack.length - 1; s >= 1; s--) {
          if (stack[s].tag === "p") { stack.length = s; break; }
        }
      }
      const node = { nodeType: "element", tag, attrs: parseAttributes(rawAttrs.replace(/\/\s*$/, "")), children: [] };
      top().children.push(node);
      if (!VOID_TAGS.has(tag)) stack.push(node);
      continue;
    }
    const next = input.indexOf("<", i + 1);
    const end = next === -1 ? n : next;
    pushText(input.slice(i, end));
    i = end;
  }
  return serialize(root);
}
