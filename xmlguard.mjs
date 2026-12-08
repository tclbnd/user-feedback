#!/usr/bin/env node
/**
 * xmlguard
 *
 * 订阅源（RSS 2.0 / Atom）XML 安全净化 + 前端打包产物（webpack stats /
 * SourceMap）安全审计。
 *
 * 设计原则：
 *  - 解析阶段绝不展开任何自定义/参数实体；DOCTYPE / ENTITY / 非法 PI 整块剥离并计数；
 *  - 富文本先拼接 CDATA、多轮（<=6）解码字符引用直至收敛，再做白名单标签/属性净化；
 *  - 分片审计全部基于规范化模块路径与完整 VLQ SourceMap 解码；
 *  - 核心逻辑不依赖 Node 内置模块，可被任意 ES 运行时导入测试；Node 专属 IO
 *    仅在 CLI / 目录审计函数中按需动态加载。
 */

export const MAX_XML_DEPTH = 64;
export const MAX_DECODE_ROUNDS = 6;

/* ------------------------------------------------------------------ */
/* 基础工具                                                            */
/* ------------------------------------------------------------------ */

const XML_PREDEFINED = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
};

const CODEPOINT_OK = (cp) =>
  Number.isInteger(cp) &&
  cp >= 1 &&
  cp <= 0x10ffff &&
  !(cp >= 0xd800 && cp <= 0xdfff);

/** 文本节点输出转义（& 必须最先替换）。 */
export function escapeHtmlText(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** 属性值序列化转义。 */
function escapeAttrValue(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/**
 * URL 安全判定（同时用于 feed <link> 与白名单 a[href]/img[src]）。
 * 先剔除 C0 控制字符与 DEL（含 Tab/换行/空格，防止 `java\tscript:` 之类拆分），
 * 再要求协议属于 http/https/mailto，或为单斜杠开头的站内绝对路径（拒绝 // 协议相对）。
 */
export function isSafeUrl(raw) {
  if (raw == null) return false;
  const v = String(raw).replace(/[\u0000- \u007f]/g, "");
  if (v === "") return false;
  if (v.charAt(0) === "/") return v.charAt(1) !== "/";
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(v);
  if (!m) return false;
  const scheme = m[1].toLowerCase();
  return scheme === "http" || scheme === "https" || scheme === "mailto";
}

/* -------------------- 纯 JS Base64 / UTF-8（SourceMap 用） ---------- */

const B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_VALUE = new Map();
for (let i = 0; i < 64; i++) B64_VALUE.set(B64_ALPHABET.charAt(i), i);

function base64DecodeUtf8(b64) {
  const clean = String(b64).replace(/[^A-Za-z0-9+/=]/g, "");
  const bytes = [];
  let acc = 0;
  let bits = 0;
  for (let i = 0; i < clean.length; i++) {
    const ch = clean.charAt(i);
    if (ch === "=") break;
    const v = B64_VALUE.get(ch);
    if (v === undefined) continue;
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes.push((acc >> bits) & 0xff);
      acc &= bits === 0 ? 0 : (1 << bits) - 1;
    }
  }
  let out = "";
  let p = 0;
  while (p < bytes.length) {
    const b = bytes[p++];
    let cp;
    if (b < 0x80) {
      cp = b;
    } else if (b < 0xc0) {
      cp = b & 0x3f; // 非法首字节，宽松处理
    } else if (b < 0xe0) {
      cp = ((b & 0x1f) << 6) | (bytes[p++] & 0x3f);
    } else if (b < 0xf0) {
      cp = ((b & 0x0f) << 12) | ((bytes[p++] & 0x3f) << 6) | (bytes[p++] & 0x3f);
    } else {
      cp =
        ((b & 0x07) << 18) |
        ((bytes[p++] & 0x3f) << 12) |
        ((bytes[p++] & 0x3f) << 6) |
        (bytes[p++] & 0x3f);
    }
    if (cp >= 0x10000) {
      cp -= 0x10000;
      out += String.fromCharCode(0xd800 + (cp >> 10), 0xdc00 + (cp & 0x3ff));
    } else {
      out += String.fromCharCode(cp);
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* XML / HTML 标记扫描原语                                             */
/* ------------------------------------------------------------------ */

/**
 * 从 s[start]（必须是 '<'）解析一个标签。
 * 正确处理引号包裹的 '>'、自闭合、重复属性与命名空间冒号。
 * 返回 null 表示这里不是标签（调用方按字面 '<' 文本处理）。
 */
export function parseMarkupTag(s, start) {
  const n = s.length;
  let i = start + 1;
  let closing = false;
  if (s.charAt(i) === "/") {
    closing = true;
    i++;
  }
  const nameStart = i;
  if (i >= n || !/[A-Za-z_:]/.test(s.charAt(i))) return null;
  i++;
  while (i < n && /[A-Za-z0-9_:.-]/.test(s.charAt(i))) i++;
  const name = s.slice(nameStart, i).toLowerCase();

  const attrs = [];
  let selfClosing = false;
  while (i < n) {
    while (i < n && /\s/.test(s.charAt(i))) i++;
    if (i >= n) break;
    const c = s.charAt(i);
    if (c === ">") {
      i++;
      break;
    }
    if (c === "/") {
      if (s.charAt(i + 1) === ">") {
        selfClosing = true;
        i += 2;
        break;
      }
      i++;
      continue;
    }
    const anStart = i;
    while (i < n && !/[\s=/>]/.test(s.charAt(i))) i++;
    const aname = s.slice(anStart, i);
    while (i < n && /\s/.test(s.charAt(i))) i++;
    let value = "";
    if (s.charAt(i) === "=") {
      i++;
      while (i < n && /\s/.test(s.charAt(i))) i++;
      const q = s.charAt(i);
      if (q === '"' || q === "'") {
        i++;
        const vStart = i;
        while (i < n && s.charAt(i) !== q) i++;
        value = s.slice(vStart, i);
        if (s.charAt(i) === q) i++;
      } else {
        const vStart = i;
        while (i < n && !/[\s>]/.test(s.charAt(i))) i++;
        value = s.slice(vStart, i);
      }
    }
    if (aname) attrs.push({ name: aname.toLowerCase(), value });
  }
  return { name, closing, selfClosing, attrs, start, end: i };
}

/**
 * 读取 `<!...` 标记声明的结束位置（返回结束 '>' 之后的下标）。
 * 感知引号与 DTD 内部子集的方括号嵌套，避免 DOCTYPE 内 `>` 提前截断。
 */
function readMarkupDeclEnd(s, start) {
  const n = s.length;
  let i = start + 2;
  let bracketDepth = 0;
  let quote = "";
  while (i < n) {
    const ch = s.charAt(i);
    if (quote) {
      if (ch === quote) quote = "";
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "[") {
      bracketDepth++;
    } else if (ch === "]") {
      bracketDepth--;
    } else if (ch === ">" && bracketDepth === 0) {
      return i + 1;
    }
    i++;
  }
  return n;
}

/** 移除所有 CDATA 段定界符并拼接内容（提前 `]]>` 闭合逃逸同样被展开为普通标记）。 */
function unwrapCdataMarkers(s) {
  return String(s).replace(/<!\[CDATA\[/g, "").replace(/\]\]>/g, "");
}

/* ------------------------------------------------------------------ */
/* 字符引用解码（仅 XML 五预定义 + 合法数字引用；未知自定义实体丢弃计数） */
/* ------------------------------------------------------------------ */

const XML_REF_RE = /&(?:#x([0-9a-fA-F]+)|#(\d+)|([A-Za-z][A-Za-z0-9_.-]*));/g;
/** 内容中出现的参数实体引用（合法位置仅在 DTD 内，已随 DOCTYPE 整块剥离）。 */
const PARAM_REF_RE = /%[A-Za-z_][A-Za-z0-9_.-]*;/g;

function decodeXmlOnce(s, counters) {
  return s.replace(XML_REF_RE, (full, hex, dec, name) => {
    if (hex !== undefined) {
      const cp = parseInt(hex, 16);
      if (CODEPOINT_OK(cp)) return String.fromCodePoint(cp);
      counters.xxe.n++;
      return "";
    }
    if (dec !== undefined) {
      const cp = parseInt(dec, 10);
      if (CODEPOINT_OK(cp)) return String.fromCodePoint(cp);
      counters.xxe.n++;
      return "";
    }
    if (name && Object.prototype.hasOwnProperty.call(XML_PREDEFINED, name)) {
      return XML_PREDEFINED[name];
    }
    // 未知自定义实体引用（如 &xxe;）：绝不展开，直接丢弃并计数。
    counters.xxe.n++;
    return "";
  });
}

/** 多轮解码直至收敛（最多 rounds 轮），可穿透多重实体编码。 */
function decodeXmlRounds(s, rounds, counters) {
  let cur = String(s);
  for (let r = 0; r < rounds; r++) {
    const decoded = decodeXmlOnce(cur, counters);
    const stripped = decoded.replace(PARAM_REF_RE, () => {
      counters.xxe.n++;
      return "";
    });
    if (stripped === cur) break;
    cur = stripped;
  }
  return cur;
}

/* ------------------------------------------------------------------ */
/* 文档层安全扫描：DOCTYPE / ENTITY / PI / 嵌套深度                     */
/* ------------------------------------------------------------------ */

function analyzeDocument(raw, counters) {
  const n = raw.length;
  let i = 0;
  let depth = 0;
  let cutAt = -1;

  while (i < n) {
    const lt = raw.indexOf("<", i);
    if (lt === -1) break;

    if (raw.startsWith("<!--", lt)) {
      const end = raw.indexOf("-->", lt + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (raw.startsWith("<![CDATA[", lt)) {
      const end = raw.indexOf("]]>", lt + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (raw.startsWith("<?", lt)) {
      const end = raw.indexOf("?>", lt + 2);
      const bodyEnd = end === -1 ? n : end;
      const body = raw.slice(lt + 2, bodyEnd);
      const prefix = raw.slice(0, lt);
      // XML 声明目标 `xml` 大小写敏感且只允许出现在文档最开头（最多前置 BOM/空白）。
      const isLeadingXmlDecl =
        /^xml(?:\s|$)/.test(body) && /^[﻿\s]*$/.test(prefix);
      if (!isLeadingXmlDecl) counters.xxe.n++;
      i = end === -1 ? n : end + 2;
      continue;
    }
    if (raw.startsWith("<!", lt)) {
      const end = readMarkupDeclEnd(raw, lt);
      const decl = raw.slice(lt, end);
      if (/^<!DOCTYPE\b/i.test(decl)) {
        counters.xxe.n++;
        // DTD 内部子集中的每个 ENTITY 声明同样是被禁止的文档实体构造。
        const entRe = /<!ENTITY\b[\s\S]*?>/gi;
        let em;
        while ((em = entRe.exec(decl)) !== null) counters.xxe.n++;
      } else if (/^<!ENTITY\b/i.test(decl)) {
        counters.xxe.n++;
      }
      i = end;
      continue;
    }

    const tag = parseMarkupTag(raw, lt);
    if (!tag) {
      i = lt + 1;
      continue;
    }
    if (tag.closing) {
      if (depth > 0) depth--;
    } else if (!tag.selfClosing) {
      depth++;
      if (depth > MAX_XML_DEPTH) {
        counters.xxe.n++;
        cutAt = lt; // 超出 64 层：从该标签起截断拦截
        break;
      }
    }
    i = tag.end;
  }
  return { cutAt };
}

/**
 * 查找所有 <item>/<entry> 元素，返回其内部原始 XML（含 CDATA / 嵌套标记）。
 * 扫描对 CDATA、注释、声明透明，不会把 CDATA 内的伪标签当作结构。
 */
function findFeedElements(raw, wanted) {
  const results = [];
  const n = raw.length;
  let i = 0;
  const stack = [];

  while (i < n) {
    const lt = raw.indexOf("<", i);
    if (lt === -1) break;

    if (raw.startsWith("<!--", lt)) {
      const end = raw.indexOf("-->", lt + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (raw.startsWith("<![CDATA[", lt)) {
      const end = raw.indexOf("]]>", lt + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (raw.startsWith("<!", lt)) {
      i = readMarkupDeclEnd(raw, lt);
      continue;
    }
    if (raw.startsWith("<?", lt)) {
      const end = raw.indexOf("?>", lt + 2);
      i = end === -1 ? n : end + 2;
      continue;
    }

    const tag = parseMarkupTag(raw, lt);
    if (!tag) {
      i = lt + 1;
      continue;
    }

    if (tag.closing) {
      for (let k = stack.length - 1; k >= 0; k--) {
        if (stack[k].name === tag.name) {
          const frame = stack[k];
          if (frame.wanted) {
            results.push({
              name: frame.name,
              inner: raw.slice(frame.innerStart, lt),
            });
          }
          stack.length = k;
          break;
        }
      }
      i = tag.end;
      continue;
    }

    if (tag.selfClosing) {
      i = tag.end;
      continue;
    }

    stack.push({
      name: tag.name,
      innerStart: tag.end,
      wanted: wanted.has(tag.name),
    });
    i = tag.end;
  }
  return results;
}

/** 在一段条目内部查找首个指定字段元素，返回内部原文与属性。 */
function findField(block, fieldName) {
  const target = fieldName.toLowerCase();
  const n = block.length;
  let i = 0;
  while (i < n) {
    const lt = block.indexOf("<", i);
    if (lt === -1) return null;
    if (block.startsWith("<!--", lt)) {
      const end = block.indexOf("-->", lt + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (block.startsWith("<![CDATA[", lt)) {
      const end = block.indexOf("]]>", lt + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (block.startsWith("<!", lt) || block.startsWith("<?", lt)) {
      i = block.startsWith("<!", lt)
        ? readMarkupDeclEnd(block, lt)
        : (() => {
            const e = block.indexOf("?>", lt + 2);
            return e === -1 ? n : e + 2;
          })();
      continue;
    }
    const tag = parseMarkupTag(block, lt);
    if (!tag) {
      i = lt + 1;
      continue;
    }
    if (tag.name === target && !tag.closing) {
      if (tag.selfClosing) return { inner: "", attrs: tag.attrs };
      // 找到匹配闭合（感知 CDATA，避免内容中的同名标签干扰）
      let j = tag.end;
      const depthStack = [target];
      while (j < n) {
        const nextLt = block.indexOf("<", j);
        if (nextLt === -1) return { inner: block.slice(tag.end), attrs: tag.attrs };
        if (block.startsWith("<!--", nextLt)) {
          const e = block.indexOf("-->", nextLt + 4);
          j = e === -1 ? n : e + 3;
          continue;
        }
        if (block.startsWith("<![CDATA[", nextLt)) {
          const e = block.indexOf("]]>", nextLt + 9);
          j = e === -1 ? n : e + 3;
          continue;
        }
        const t2 = parseMarkupTag(block, nextLt);
        if (!t2) {
          j = nextLt + 1;
          continue;
        }
        if (t2.closing && t2.name === target) {
          depthStack.pop();
          if (depthStack.length === 0) {
            return { inner: block.slice(tag.end, nextLt), attrs: tag.attrs };
          }
        } else if (!t2.closing && !t2.selfClosing && t2.name === target) {
          depthStack.push(target);
        }
        j = t2.end;
      }
      return { inner: block.slice(tag.end), attrs: tag.attrs };
    }
    i = tag.end;
  }
  return null;
}

/** 把字段内的 XML 文本（含 CDATA）转为纯文本：严格解码引用，未知实体丢弃计数。 */
function xmlTextToPlain(inner, counters) {
  return decodeXmlRounds(unwrapCdataMarkers(inner), MAX_DECODE_ROUNDS, counters).trim();
}

/* ------------------------------------------------------------------ */
/* 富文本白名单净化器                                                   */
/* ------------------------------------------------------------------ */

const WHITELIST_TAGS = new Set([
  "p", "br", "b", "strong", "i", "em", "u",
  "ul", "ol", "li", "a", "img", "code", "pre",
  "blockquote", "span",
  "h1", "h2", "h3", "h4", "h5", "h6",
]);

/** 危险容器标签：标签连同内部文本整体移除。 */
const DANGER_CONTAINER_TAGS = new Set([
  "script", "style", "iframe", "object", "embed",
  "svg", "math", "form", "textarea", "noscript",
  "template", "title", "xmp",
]);

/** 危险空标签 / 交互标签：移除标签本身。 */
const DANGER_DROP_TAGS = new Set([
  "meta", "base", "link", "input", "button",
]);

const VOID_WHITELIST_TAGS = new Set(["br", "img"]);

const ALLOWED_ATTRS = {
  a: new Set(["href", "title"]),
  img: new Set(["src", "alt"]),
  code: new Set(["class"]),
  pre: new Set(["class"]),
};

const DANGEROUS_ATTR_NAMES = new Set(["style", "srcdoc", "formaction"]);
const SAFE_CLASS_RE = /^[a-zA-Z0-9_ -]*$/; // 仅允许字母数字、下划线、连字符与空格（多 class），'-' 置于类末避免区间歧义

/** 原始文本类危险容器：其内容按原始文本解析，未找到闭合时剩余输入都属于它。 */
const RAWTEXT_DANGER_TAGS = new Set(["script", "style", "xmp", "textarea", "title", "noscript"]);

/**
 * 查找危险容器开标签对应的闭合位置，返回闭合 '>' 之后下标；无闭合返回 -1。
 */
function findDangerCloseEnd(s, from, name) {
  const re = new RegExp(`</${name}(?=[\\s/>])[\\s\\S]*?>`, "gi");
  re.lastIndex = from;
  const m = re.exec(s);
  if (!m) return -1;
  return m.index + m[0].length;
}

/**
 * 计算一个白名单标签最终保留的属性。
 * 重复属性策略：同名属性出现多次时，任一取值不合规即拒绝整个标签；
 * 全部合规时仅保留首个规范值。
 * 返回 { attrs: [{name,value}], rejectTag: boolean }。
 */
function buildSafeAttributes(tagName, attrs, counters) {
  const allowed = ALLOWED_ATTRS[tagName] || new Set();
  const groups = new Map();
  for (const a of attrs) {
    let list = groups.get(a.name);
    if (!list) {
      list = [];
      groups.set(a.name, list);
    }
    list.push(a.value);
  }

  const kept = [];
  let rejectTag = false;

  for (const [aname, values] of groups) {
    const duplicated = values.length > 1;
    const isEventHandler = /^on/i.test(aname);
    const isDangerNamed = DANGEROUS_ATTR_NAMES.has(aname);

    if (isEventHandler || isDangerNamed) {
      // 每个危险属性出现都计数并移除。
      counters.xss.n += values.length;
      if (duplicated) rejectTag = true; // 重复危险属性覆盖 -> 拒绝放行整个标签
      continue;
    }

    if (!allowed.has(aname)) {
      // 非白名单属性（id/class/target/data-* 等）一律剥离，不计数。
      continue;
    }

    const valueSafe = (v) => {
      if (aname === "href" || aname === "src") return isSafeUrl(v);
      if (aname === "class") return SAFE_CLASS_RE.test(v);
      return true; // title / alt 等纯文本属性，序列化时转义
    };

    let groupBad = false;
    for (const v of values) {
      if (!valueSafe(v)) {
        counters.xss.n++;
        groupBad = true;
      }
    }
    if (groupBad) {
      if (duplicated) rejectTag = true; // 重复同名属性中含危险值 -> 整标签拦截
      continue; // 单条 URL/class 违规：仅丢弃该属性
    }
    kept.push({ name: aname, value: values[0] });
  }

  return { attrs: kept, rejectTag };
}

/**
 * 白名单 HTML 净化。输入必须是已完成 CDATA 拼接与多轮实体解码的字符串。
 * 输出规范、可直接作为 HTML 片段使用。
 */
export function purifyHtml(html, counters = { xss: { n: 0 } }) {
  const cx = counters && counters.xss ? counters : { xss: { n: 0 } };
  const out = [];
  const emitStack = []; // 已实际序列化的非 void 白名单开标签
  const s = String(html == null ? "" : html);
  const n = s.length;
  let i = 0;

  while (i < n) {
    const lt = s.indexOf("<", i);
    if (lt === -1) {
      out.push(escapeHtmlText(s.slice(i)));
      break;
    }
    out.push(escapeHtmlText(s.slice(i, lt)));

    // 注释整体移除（输出不得残留未闭合注释）。
    if (s.startsWith("<!--", lt)) {
      const end = s.indexOf("-->", lt + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    // 残留 CDATA 段整体移除。
    if (s.startsWith("<![CDATA[", lt)) {
      const end = s.indexOf("]]>", lt + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    // 其它标记声明（<!DOCTYPE> 等）与处理指令整体移除。
    if (s.startsWith("<!", lt)) {
      i = readMarkupDeclEnd(s, lt);
      continue;
    }
    if (s.startsWith("<?", lt)) {
      const end = s.indexOf("?>", lt + 2);
      i = end === -1 ? n : end + 2;
      continue;
    }

    const tag = parseMarkupTag(s, lt);
    if (!tag) {
      // 形如 "<3"、"< 文本" 的非标签 '<'，按字面转义输出。
      out.push("&lt;");
      i = lt + 1;
      continue;
    }
    i = tag.end;

    if (tag.closing) {
      if (WHITELIST_TAGS.has(tag.name) && !VOID_WHITELIST_TAGS.has(tag.name)) {
        // 仅当对应开标签确实放行时才输出闭合，避免被拒绝标签产生游离闭合。
        const k = emitStack.lastIndexOf(tag.name);
        if (k !== -1) {
          out.push(`</${tag.name}>`);
          emitStack.length = k;
        }
      }
      // 危险/未知/被拒标签的闭合符直接省略。
      continue;
    }

    if (DANGER_CONTAINER_TAGS.has(tag.name)) {
      cx.xss.n++;
      const closeEnd = findDangerCloseEnd(s, tag.end, tag.name);
      if (closeEnd !== -1) {
        i = closeEnd; // 整块（含内部文本与闭合标签）移除
      } else if (RAWTEXT_DANGER_TAGS.has(tag.name)) {
        i = n; // 未闭合的原始文本元素：浏览器会把剩余内容当作其文本，整体截断
      } else {
        i = tag.end; // 无闭合的普通/外形容器：仅移除危险开标签，继续净化后续内容
      }
      continue;
    }
    if (DANGER_DROP_TAGS.has(tag.name)) {
      cx.xss.n++;
      continue;
    }
    if (!WHITELIST_TAGS.has(tag.name)) {
      // 非白名单标签：解包（保留内部文本与已净化的子标签）；
      // 其携带的 on*/style/srcdoc/formaction 等危险属性随标签一起不输出，但仍计数。
      for (const a of tag.attrs) {
        if (/^on/i.test(a.name) || DANGEROUS_ATTR_NAMES.has(a.name)) cx.xss.n++;
      }
      continue;
    }

    const decision = buildSafeAttributes(tag.name, tag.attrs, cx);
    if (decision.rejectTag) {
      // 重复属性覆盖攻击：拒绝放行该开标签；其子节点仍按白名单继续净化。
      continue;
    }

    let serialized = `<${tag.name}`;
    for (const a of decision.attrs) {
      serialized += ` ${a.name}="${escapeAttrValue(a.value)}"`;
    }
    serialized += ">";
    out.push(serialized);
    if (!VOID_WHITELIST_TAGS.has(tag.name)) emitStack.push(tag.name);
  }

  return out.join("");
}

/* ------------------------------------------------------------------ */
/* 订阅文档主入口                                                       */
/* ------------------------------------------------------------------ */

/**
 * 净化订阅文档，返回 README 约定的 JSON 结构（纯函数，无 IO）。
 */
export function sanitizeXml(rawInput) {
  const raw = String(rawInput == null ? "" : rawInput);
  const counters = { xxe: { n: 0 }, xss: { n: 0 } };

  const { cutAt } = analyzeDocument(raw, counters);
  const scanSource = cutAt >= 0 ? raw.slice(0, cutAt) : raw;

  const elements = findFeedElements(scanSource, new Set(["item", "entry"]));
  const items = [];

  for (const el of elements) {
    const isAtom = el.name === "entry";

    // 标题：纯文本化 + HTML 转义。
    let title = "";
    const titleField = findField(el.inner, "title");
    if (titleField) title = escapeHtmlText(xmlTextToPlain(titleField.inner, counters));

    // 链接：Atom 优先 href 属性，RSS 取链接文本；统一协议白名单。
    let link = "";
    const linkField = findField(el.inner, "link");
    if (linkField) {
      let rawLink = "";
      const hrefAttr = linkField.attrs.find((a) => a.name === "href");
      if (hrefAttr && hrefAttr.value !== "") {
        rawLink = decodeXmlRounds(hrefAttr.value, MAX_DECODE_ROUNDS, counters);
      } else {
        rawLink = xmlTextToPlain(linkField.inner, counters);
      }
      const cleaned = rawLink.replace(/[\u0000-\u001f\u007f]/g, "").trim();
      if (cleaned !== "") {
        const normalized = cleaned.replace(/[\u0000- \u007f]/g, "");
        if (isSafeUrl(normalized)) {
          link = normalized;
        } else {
          counters.xss.n++;
          link = "";
        }
      }
    }

    // 正文：RSS 优先 content:encoded 再 description；Atom 优先 content 再 summary。
    const bodyCandidates = isAtom
      ? ["content", "summary"]
      : ["content:encoded", "description"];
    let contentHtml = "";
    for (const fname of bodyCandidates) {
      const field = findField(el.inner, fname);
      if (!field) continue;
      const combined = unwrapCdataMarkers(field.inner);
      const decoded = decodeXmlRounds(combined, MAX_DECODE_ROUNDS, counters);
      const purified = purifyHtml(decoded, counters);
      if (purified.trim() !== "") {
        contentHtml = purified;
        break;
      }
      // 首个候选存在但被完全净化为空时，继续尝试下一个候选字段。
      contentHtml = purified;
    }

    items.push({ title, link, content_html: contentHtml });
  }

  return {
    ok: true,
    items,
    blocked_xxe: counters.xxe.n,
    blocked_xss: counters.xss.n,
  };
}

/* ------------------------------------------------------------------ */
/* Bundle 审计：模块路径规范化 / 重复归并 / 环路                         */
/* ------------------------------------------------------------------ */

/**
 * 规范化 webpack 模块路径：
 * 取最后一个 '!' 之后（去 loader 链）-> 去 '?' query -> 去 webpack:///
 * -> 反斜杠转正斜杠 -> 去开头 './'。
 */
export function normalizeModuleName(name) {
  let p = String(name == null ? "" : name);
  const bang = p.lastIndexOf("!");
  if (bang >= 0) p = p.slice(bang + 1);
  const q = p.indexOf("?");
  if (q >= 0) p = p.slice(0, q);
  p = p.replace(/^webpack:\/\/\//, "").replace(/^webpack:\/\//, "");
  p = p.replace(/\\/g, "/");
  while (p.startsWith("./")) p = p.slice(2);
  return p;
}

function chunkNameOf(chunk, idToName) {
  if (chunk == null) return "";
  if (typeof chunk === "string") return chunk;
  if (chunk.name != null) return String(chunk.name);
  if (chunk.id != null) {
    const mapped = idToName && idToName.get(String(chunk.id));
    return mapped != null ? mapped : String(chunk.id);
  }
  return "";
}

const EMPTY_SET = new Set();

/**
 * 枚举有向图中全部去重简单有向环。
 * 每个环只在其字典序最小节点作为起点时被枚举，输出时旋转为最小节点开头并在末尾重复。
 */
export function enumerateChunkCycles(adjacency) {
  const nodes = [...adjacency.keys()].sort();
  const cycles = [];
  const seen = new Set();
  const emit = (path) => {
    const cycle = [...path, path[0]];
    const key = cycle.join("\u0000");
    if (!seen.has(key)) {
      seen.add(key);
      cycles.push(cycle);
    }
  };

  for (const start of nodes) {
    if (!adjacency.has(start)) continue;
    const path = [start];
    const onPath = new Set([start]);

    const dfs = (cur) => {
      const nexts = adjacency.get(cur) || EMPTY_SET;
      for (const nb of nexts) {
        if (nb === start) {
          emit(path); // 回到起点 => 一个简单环（含自环 [start, start]）
          continue;
        }
        // 仅经过不小于起点的节点 => 保证每个环以字典序最小节点唯一枚举。
        if (onPath.has(nb) || nb < start) continue;
        if (!adjacency.has(nb)) continue;
        onPath.add(nb);
        path.push(nb);
        dfs(nb);
        path.pop();
        onPath.delete(nb);
      }
    };
    dfs(start);
  }

  const cmpArrays = (a, b) => {
    const len = Math.min(a.length, b.length);
    for (let k = 0; k < len; k++) {
      if (a[k] < b[k]) return -1;
      if (a[k] > b[k]) return 1;
    }
    return a.length - b.length;
  };
  cycles.sort(cmpArrays);
  return cycles;
}

const FORBIDDEN_MODULE_RE = [
  /(^|\/)\.env(\.|$)/,
  /(^|\/)(server|internal|private|__tests__|mocks?)\//,
  /\.test\.[jt]sx?$/,
  /^node:/,
];

const ENV_REF_RE = /process\.env\.((?:SECRET|PRIVATE|TOKEN|API_KEY|PASSWORD)[A-Z0-9_]*)/g;

/* ------------------------------------------------------------------ */
/* SourceMap VLQ 解码与凭据逆向定位                                     */
/* ------------------------------------------------------------------ */

const VLQ_VALUE = new Map();
for (let i = 0; i < 64; i++) VLQ_VALUE.set(B64_ALPHABET.charAt(i), i);

/** 解码一个 Base64-VLQ 值，返回 [value, nextIndex]（含负数增量）。 */
function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  for (;;) {
    const digit = VLQ_VALUE.get(str.charAt(pos++)) ?? 0;
    const continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
    if (!continuation) break;
  }
  const negative = result & 1;
  const value = result >> 1;
  return [negative ? -value : value, pos];
}

const SECRET_PATTERNS = [
  { kind: "aws_key", re: /AKIA[0-9A-Z]{16}/g },
  { kind: "github_token", re: /ghp_[A-Za-z0-9]{20,}/g },
  { kind: "private_key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----/g },
  { kind: "bearer_secret", re: /sk_live_[A-Za-z0-9]{16,}/g },
];

/**
 * 解码单个 SourceMap（standard v3 或 index map 的一个 section.map），
 * 对 sourcesContent 中的凭据做命中行 -> 生成位置反查。
 * offset 为 index map 段偏移（0-based line/column）。
 */
function extractSecretsFromMap(map, genFile, offset, sink) {
  if (!map || typeof map !== "object" || !Array.isArray(map.sources)) return;
  const sources = map.sources;
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const offLine = (offset && offset.line) || 0;
  const offCol = (offset && offset.column) || 0;

  // 解码 mappings，建立 (sourceIdx, origLine) -> 生成段列表。
  const segmentsBySourceLine = new Map();
  const mappings = typeof map.mappings === "string" ? map.mappings : "";
  const lines = mappings.split(";");
  let prevSrc = 0;
  let prevOrigLine = 0;
  let prevOrigCol = 0;

  for (let gl = 0; gl < lines.length; gl++) {
    const segments = lines[gl].split(",");
    let genCol = 0;
      for (const seg of segments) {
        if (seg === "") continue;
        const vals = [];
        let q = 0;
        while (q < seg.length) {
          const [v, nq] = decodeVlqAt(seg, q);
          vals.push(v);
          if (nq <= q) break; // 防御：VLQ 未前进
          q = nq;
        }
        if (vals.length === 0) continue;
      genCol += vals[0];
      let srcIdx = prevSrc;
      let origLine = prevOrigLine;
      let origCol = prevOrigCol;
      if (vals.length >= 4) {
        srcIdx += vals[1];
        origLine += vals[2];
        origCol += vals[3];
        prevSrc = srcIdx;
        prevOrigLine = origLine;
        prevOrigCol = origCol;
      }
      const rec = {
        genLine: gl + offLine,
        genCol: genCol + offCol,
        srcIdx,
        origLine,
        origCol,
      };
      const key = srcIdx + "|" + origLine;
      let arr = segmentsBySourceLine.get(key);
      if (!arr) {
        arr = [];
        segmentsBySourceLine.set(key, arr);
      }
      arr.push(rec);
    }
  }

  for (let ci = 0; ci < contents.length; ci++) {
    const text = typeof contents[ci] === "string" ? contents[ci] : "";
    if (!text) continue;
    const sourceName = normalizeModuleName(sources[ci] != null ? sources[ci] : `source-${ci}`);

    for (const { kind, re } of SECRET_PATTERNS) {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(text)) !== null) {
        const origLine1 = text.slice(0, m.index).split("\n").length; // 1-based
        const origLine0 = origLine1 - 1;

        let candidates = segmentsBySourceLine.get(ci + "|" + origLine0);
        if (!candidates || candidates.length === 0) {
          // 回退：该源中不晚于命中行的最近映射行。
          let bestKey = null;
          for (const key of segmentsBySourceLine.keys()) {
            const [si, ol] = key.split("|").map(Number);
            if (si === ci && ol <= origLine0 && (bestKey === null || ol > Number(bestKey.split("|")[1]))) {
              bestKey = key;
            }
          }
          if (bestKey) candidates = segmentsBySourceLine.get(bestKey);
        }

        let genLine = 1;
        let genCol = 1;
        if (candidates && candidates.length > 0) {
          // 命中行存在映射：取最左生成位置（列最小，并列取行最小）。
          const pick = candidates.reduce((a, b) => {
            if (b.genCol < a.genCol) return b;
            if (b.genCol === a.genCol && b.genLine < a.genLine) return b;
            return a;
          });
          genLine = pick.genLine + 1;
          genCol = pick.genCol + 1;
        }

        sink.push({
          kind,
          source: sourceName,
          orig_line: origLine1,
          gen_file: genFile,
          gen_line: genLine,
          gen_col: genCol,
        });
        if (m.index === re.lastIndex) re.lastIndex++; // 防御零宽死循环
      }
    }
  }
}

/** POSIX 风格相对路径解析（基准根为 dist 根）。 */
function resolvePosixRel(baseDir, rel) {
  let p = String(rel).split(/[?#]/)[0];
  if (p.startsWith("/")) p = p.slice(1);
  const parts = (baseDir ? baseDir.split("/") : []).filter(Boolean);
  for (const seg of p.split("/")) {
    if (seg === "" || seg === ".") continue;
    if (seg === "..") parts.pop();
    else parts.push(seg);
  }
  return parts.join("/");
}

function stripMapSuffix(relPath) {
  return relPath.replace(/\.map$/i, "");
}

/** 从 JS/MJS 文本中提取 sourceMappingURL 引用并解析其中的 map。 */
function collectSecretFindings(files) {
  const findings = [];
  const mapByPath = new Map();
  for (const f of files) {
    if (/\.map$/i.test(f.path)) mapByPath.set(f.path, f.text);
  }
  // 已通过 JS/MJS 的 sourceMappingURL 引用消费过的 map，不再按独立 map 兜底重复报告。
  const referencedMapPaths = new Set();

  const parseAndSink = (mapText, genFile) => {
    let mapJson;
    try {
      mapJson = JSON.parse(mapText);
    } catch {
      return;
    }
    if (mapJson && Array.isArray(mapJson.sections)) {
      for (const sec of mapJson.sections) {
        if (sec && sec.map) {
          extractSecretsFromMap(sec.map, genFile, sec.offset || { line: 0, column: 0 }, findings);
        }
      }
    } else {
      extractSecretsFromMap(mapJson, genFile, { line: 0, column: 0 }, findings);
    }
  };

  const directiveRegexes = [
    /\/\/[#@][ \t]*sourceMappingURL=(\S+)/g,
    /\/\*[#@][ \t]*sourceMappingURL=(\S+?)[ \t]*\*\//g,
  ];

  for (const f of files) {
    if (!/\.(js|mjs)$/i.test(f.path)) continue;
    const text = f.text;
    for (const re of directiveRegexes) {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(text)) !== null) {
        const url = m[1].replace(/[)\s]+$/, "");
        if (url.startsWith("data:")) {
          const comma = url.indexOf(",");
          const payload = comma >= 0 ? url.slice(comma + 1) : "";
          if (/;base64(?:,|$)/.test(url.slice(0, comma >= 0 ? comma : url.length))) {
            parseAndSink(base64DecodeUtf8(payload), f.path);
          } else {
            try {
              parseAndSink(decodeURIComponent(payload), f.path);
            } catch {
              /* ignore malformed inline map */
            }
          }
          continue;
        }
        const baseDir = f.path.split("/").slice(0, -1).join("/");
        const mapPath = resolvePosixRel(baseDir, url);
        const mapText = mapByPath.get(mapPath);
        if (mapText != null) {
          referencedMapPaths.add(mapPath);
          parseAndSink(mapText, f.path);
        }
      }
    }
  }

  // 直接扫描独立 .map 文件（仅兜底未被任何 JS/MJS 引用的 map）。
  for (const f of files) {
    if (!/\.map$/i.test(f.path)) continue;
    if (referencedMapPaths.has(f.path)) continue;
    parseAndSink(f.text, stripMapSuffix(f.path));
  }

  // 去重 + 排序。
  const seen = new Set();
  const deduped = [];
  for (const fnd of findings) {
    const key = [fnd.gen_file, fnd.gen_line, fnd.gen_col, fnd.kind].join("\u0000");
    if (seen.has(key)) continue;
    seen.add(key);
    deduped.push(fnd);
  }
  deduped.sort((a, b) => {
    if (a.gen_file !== b.gen_file) return a.gen_file < b.gen_file ? -1 : 1;
    if (a.gen_line !== b.gen_line) return a.gen_line - b.gen_line;
    if (a.gen_col !== b.gen_col) return a.gen_col - b.gen_col;
    return a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0;
  });
  return deduped;
}

/* ------------------------------------------------------------------ */
/* Bundle 审计纯主入口                                                  */
/* ------------------------------------------------------------------ */

/**
 * @param {object} stats webpack-stats.json 解析结果
 * @param {Array<{path:string,text:string}>} files dist 下全部 js/mjs/map 文本（path 为相对 dist 的 POSIX 路径）
 */
export function auditBundleData(stats, files) {
  const s = stats && typeof stats === "object" ? stats : {};
  const artifactFiles = Array.isArray(files) ? files : [];

  // chunk id -> name 映射（顶层 modules.chunks 可能引用 id）。
  const idToName = new Map();
  for (const ch of s.chunks || []) {
    if (ch && typeof ch === "object") {
      if (ch.id != null) idToName.set(String(ch.id), chunkNameOf(ch));
      if (ch.name != null) idToName.set(String(ch.name), String(ch.name));
    }
  }

  // ---- 重复模块归并 ----
  const moduleObs = new Map(); // norm -> { sizes:number[], chunks:Set<string> }
  const observeModule = (name, size, chunkName) => {
    const norm = normalizeModuleName(name);
    if (!norm) return;
    let e = moduleObs.get(norm);
    if (!e) {
      e = { sizes: [], chunks: new Set() };
      moduleObs.set(norm, e);
    }
    e.sizes.push(Number.isFinite(Number(size)) ? Number(size) : 0);
    if (chunkName) e.chunks.add(chunkName);
  };

  for (const ch of s.chunks || []) {
    const cname = chunkNameOf(ch, idToName);
    for (const mod of (ch && ch.modules) || []) {
      if (mod) observeModule(mod.name, mod.size, cname);
    }
  }
  for (const mod of s.modules || []) {
    if (!mod) continue;
    const chs = Array.isArray(mod.chunks) ? mod.chunks : [];
    for (const c of chs) {
      const cname =
        c && typeof c === "object"
          ? chunkNameOf(c, idToName)
          : idToName.get(String(c)) || String(c);
      observeModule(mod.name, mod.size, cname);
    }
  }

  const duplicate_modules = [];
  for (const [module, e] of moduleObs) {
    if (e.chunks.size >= 2) {
      const chunks = [...e.chunks].sort();
      const maxSize = e.sizes.reduce((mx, v) => (v > mx ? v : mx), 0);
      duplicate_modules.push({
        module,
        chunks,
        wasted_bytes: (chunks.length - 1) * maxSize,
      });
    }
  }
  duplicate_modules.sort((a, b) => (a.module < b.module ? -1 : a.module > b.module ? 1 : 0));

  // ---- 分片依赖环路 ----
  const adjacency = new Map();
  const ensureNode = (name) => {
    if (!adjacency.has(name)) adjacency.set(name, new Set());
    return adjacency.get(name);
  };
  for (const ch of s.chunks || []) {
    const from = chunkNameOf(ch, idToName);
    if (!from) continue;
    const fromSet = ensureNode(from);
    const refs = [...((ch && ch.imports) || []), ...((ch && ch.children) || [])];
    for (const r of refs) {
      if (r == null) continue;
      const to = r && typeof r === "object" ? chunkNameOf(r, idToName) : String(r);
      if (!to) continue;
      ensureNode(to);
      fromSet.add(to); // 有向边 from -> to
    }
  }
  const chunk_cycles = enumerateChunkCycles(adjacency);

  // ---- 生产配置 / 敏感模块 / 环境变量引用 ----
  const leakMap = new Map();
  const addLeak = (kind, target, detail) => {
    if (target == null || target === "") return;
    const key = kind + "\u0000" + target;
    if (leakMap.has(key)) return;
    const leak = { kind, target: String(target) };
    if (detail) leak.detail = detail;
    leakMap.set(key, leak);
  };

  if (s.mode === "production" && s.devtool !== undefined) {
    const safeDevtools = [false, null, "", "nosources-source-map"];
    if (!safeDevtools.includes(s.devtool)) {
      addLeak("devtool", String(s.devtool), "production devtool exposes source");
    }
  }

  for (const norm of moduleObs.keys()) {
    if (FORBIDDEN_MODULE_RE.some((re) => re.test(norm))) {
      addLeak("forbidden_module", norm);
    }
  }

  for (const f of artifactFiles) {
    if (!/\.(js|mjs)$/i.test(f.path)) continue;
    ENV_REF_RE.lastIndex = 0;
    let em;
    while ((em = ENV_REF_RE.exec(f.text)) !== null) {
      addLeak("env_ref", em[1]);
    }
  }

  const config_leaks = [...leakMap.values()].sort((a, b) => {
    if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
    return a.target < b.target ? -1 : a.target > b.target ? 1 : 0;
  });

  // ---- SourceMap 凭据逆向定位 ----
  const secret_findings = collectSecretFindings(artifactFiles);

  return {
    ok: true,
    duplicate_modules,
    chunk_cycles,
    config_leaks,
    secret_findings,
  };
}

/* ------------------------------------------------------------------ */
/* Node 目录审计（按需动态加载 fs/path，保证核心可在其它运行时导入）      */
/* ------------------------------------------------------------------ */

export async function auditBundleDir(distDir, fsMod, pathMod) {
  const fs = fsMod || (await import("node:fs"));
  const path = pathMod || (await import("node:path"));

  let stats = {};
  const statsPath = path.join(distDir, "webpack-stats.json");
  if (fs.existsSync(statsPath)) {
    try {
      stats = JSON.parse(fs.readFileSync(statsPath, "utf8"));
    } catch {
      stats = {};
    }
  }

  const files = [];
  const walk = (dir) => {
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of entries) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) {
        walk(full);
      } else if (/\.(js|mjs|map)$/i.test(ent.name)) {
        try {
          const rel = path.relative(distDir, full).split(path.sep).join("/");
          files.push({ path: rel, text: fs.readFileSync(full, "utf8") });
        } catch {
          /* 跳过不可读文件 */
        }
      }
    }
  };
  if (fs.existsSync(distDir)) walk(distDir);

  return auditBundleData(stats, files);
}

/** 兼容旧入口命名：审计一个 dist 目录（Node 环境，异步）。 */
export const auditBundle = auditBundleDir;

/* ------------------------------------------------------------------ */
/* 性能基准（与历史基准同一 workload，算法已线性化）                      */
/* ------------------------------------------------------------------ */

export function buildBenchXml() {
  const parts = ['<?xml version="1.0"?><rss version="2.0"><channel>'];
  const longText = "alpha beta gamma ".repeat(18);
  for (let i = 0; i < 600; i++) {
    parts.push(
      `<item><title>Post ${i}</title><link>https://site.test/p/${i}</link><description><![CDATA[<p data-x="${longText}">${longText}<a href="https://site.test/${i}" title="ok">link</a></p>]]></description></item>`
    );
  }
  parts.push("</channel></rss>");
  return parts.join("\n");
}

export function buildBenchStats() {
  const chunks = [];
  for (let c = 0; c < 30; c++) {
    const mods = [];
    for (let j = 0; j < 700; j++) {
      mods.push({
        name: `babel-loader!./src/mod_${(j + c * 37) % 3000}.js?v=1`,
        size: 420 + (j % 50),
      });
    }
    chunks.push({
      name: `chunk_${c}.js`,
      imports: [`chunk_${(c + 1) % 4}.js`],
      modules: mods,
    });
  }
  return { mode: "production", devtool: "source-map", chunks };
}

/** 纯核心基准：4 轮净化 + 6 轮审计（无 IO），供运行时自检。 */
export function benchCorePasses() {
  const xml = buildBenchXml();
  const stats = buildBenchStats();
  let sanitized = 0;
  for (let r = 0; r < 4; r++) sanitized += sanitizeXml(xml).items.length;
  let audit = null;
  for (let r = 0; r < 6; r++) audit = auditBundleData(stats, []);
  return { sanitized, audit };
}

async function runBench() {
  const now = () => (globalThis.performance && typeof globalThis.performance.now === "function"
    ? globalThis.performance.now()
    : Date.now());
  const t0 = now();

  const xml = buildBenchXml();
  let sanitized = 0;
  for (let r = 0; r < 4; r++) sanitized += sanitizeXml(xml).items.length;

  const fs = await import("node:fs");
  const os = await import("node:os");
  const path = await import("node:path");
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "xmlg-bench-"));
  let audit = null;
  try {
    const stats = buildBenchStats();
    fs.writeFileSync(path.join(tmpDir, "webpack-stats.json"), JSON.stringify(stats));

    for (let r = 0; r < 6; r++) audit = await auditBundleDir(tmpDir, fs, path);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }

  const seconds = (now() - t0) / 1000;
  return {
    ok: true,
    items: sanitized,
    dups: audit.duplicate_modules.length,
    cycles: audit.chunk_cycles.length,
    leaks: audit.config_leaks.length,
    seconds: Number(seconds.toFixed(4)),
    max_rss: process.memoryUsage().rss,
  };
}

/* ------------------------------------------------------------------ */
/* CLI 入口（仅在被 node 直接执行时启动）                                */
/* ------------------------------------------------------------------ */

function isMainModule() {
  try {
    if (typeof process === "undefined" || !process.argv || !process.argv[1]) return false;
    // 直接 `node xmlguard.mjs ...` 时 argv[1] 即本脚本（可能是绝对/相对路径）；
    // 被测试或其它模块 import 时 argv[1] 是调用方入口，不会以 xmlguard.mjs 结尾。
    return /(^|[/\\])xmlguard\.mjs$/.test(String(process.argv[1]));
  } catch {
    return false;
  }
}

async function main() {
  const argv = process.argv.slice(2);
  const cmd = argv[0];
  if (cmd === "sanitize" && argv[1]) {
    const fs = await import("node:fs");
    const raw = fs.readFileSync(argv[1], "utf8");
    process.stdout.write(JSON.stringify(sanitizeXml(raw)) + "\n");
  } else if (cmd === "bundleaudit" && argv[1]) {
    const result = await auditBundleDir(argv[1]);
    process.stdout.write(JSON.stringify(result) + "\n");
  } else if (cmd === "bench") {
    process.stdout.write(JSON.stringify(await runBench()) + "\n");
  } else {
    process.stderr.write("usage: xmlguard.mjs <sanitize|bundleaudit|bench> [arg]\n");
    process.exit(2);
  }
}

if (isMainModule()) {
  main().catch((err) => {
    process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
    process.exit(1);
  });
}
