#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import os from "node:os";

/* ===================== shared: safe resource URL rule ===================== */

const CTRL_CHAR_RE = /[\x00-\x1f\x7f]/;

function isPrivateHost(host) {
  const h = String(host || "").toLowerCase();
  if (!h) return true;
  if (h === "localhost" || h.endsWith(".local") || h.endsWith(".internal")) return true;
  if (h === "0.0.0.0") return true;
  if (h.startsWith("[")) {
    const inner = h.slice(1, -1);
    if (inner === "::1") return true;
    if (inner.startsWith("fc") || inner.startsWith("fd")) return true;
    if (inner.startsWith("fe80")) return true;
    return false;
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (m) {
    const a = Number(m[1]);
    const b = Number(m[2]);
    if (a === 10 || a === 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 192 && b === 168) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
  }
  return false;
}

function isSafeResourceUrl(raw) {
  if (typeof raw !== "string") return false;
  const u = raw.trim();
  if (!u) return false;
  if (CTRL_CHAR_RE.test(u)) return false;
  if (u.startsWith("/")) {
    if (u.startsWith("//")) return false;
    if (u.includes("..") || u.includes("\\")) return false;
    return true;
  }
  if (u.startsWith("assets/") || u.startsWith("static/")) {
    if (u.includes("..") || u.includes("\\") || u.includes("//")) return false;
    return true;
  }
  if (/^https:\/\//i.test(u)) {
    let parsed;
    try {
      parsed = new URL(u);
    } catch {
      return false;
    }
    if (parsed.protocol !== "https:") return false;
    if (parsed.username || parsed.password) return false;
    const authority = u.slice(u.indexOf("://") + 3).split(/[/?#]/, 1)[0];
    if (authority.includes("@")) return false;
    if (isPrivateHost(parsed.hostname)) return false;
    return true;
  }
  return false;
}

/* ===================== shared: HTML entity decoding ===================== */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'", colon: ":", sol: "/",
  bsol: "\\", lpar: "(", rpar: ")", equals: "=", semi: ";", period: ".",
  comma: ",", excl: "!", quest: "?", commat: "@", grave: "`", num: "#",
  dollar: "$", percnt: "%", Tab: "\t", NewLine: "\n", tab: "\t", newline: "\n",
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (m, body) => {
    if (body[0] === "#") {
      let cp;
      if (body[1] === "x" || body[1] === "X") cp = parseInt(body.slice(2), 16);
      else cp = parseInt(body.slice(1), 10);
      if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10ffff) return m;
      try {
        return String.fromCodePoint(cp);
      } catch {
        return m;
      }
    }
    if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, body)) return NAMED_ENTITIES[body];
    const lower = body.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, lower)) return NAMED_ENTITIES[lower];
    return m;
  });
}

function decodeEntitiesMulti(s) {
  let cur = s;
  for (let round = 0; round < 5; round++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function stripWsCtrl(s) {
  return s.replace(/[\s\x00-\x1f\x7f]+/g, "");
}

/* ===================== clean: metadata ===================== */

const ACTION_META_KEYS = ["openAction", "launch", "additionalActions", "js", "javascript"];
const CUSTOM_DANGER_KEYS = new Set([
  "javascript", "js", "launch", "openaction", "aa", "uri", "gotor",
  "submitform", "importdata", "rendition", "richmedia",
]);
const CUSTOM_DANGER_VALUE_RE = /\/(?:javascript|js|launch|openaction|submitform|importdata)/i;
const META_TEXT_MARK_RE = /\/(?:javascript|launch|openaction|submitform|importdata)/gi;

function isEmptyMetaValue(v) {
  if (v === undefined || v === null || v === "") return true;
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === "object") return Object.keys(v).length === 0;
  return false;
}

function cleanCustomNode(node, pathParts, out) {
  if (!node || typeof node !== "object") return;
  if (Array.isArray(node)) {
    for (let i = 0; i < node.length; i++) {
      cleanCustomNode(node[i], pathParts.concat(String(i)), out);
    }
    return;
  }
  for (const key of Object.keys(node)) {
    const val = node[key];
    const normKey = key.replace(/^\/+/, "").toLowerCase();
    const dotted = pathParts.concat(key).join(".");
    if (CUSTOM_DANGER_KEYS.has(normKey) || (typeof val === "string" && CUSTOM_DANGER_VALUE_RE.test(val))) {
      delete node[key];
      out.blocked_action++;
      out.violations.push("meta.custom:" + dotted);
      continue;
    }
    if (val && typeof val === "object") cleanCustomNode(val, pathParts.concat(key), out);
  }
}

function cleanMetadata(meta, out) {
  if (!meta || typeof meta !== "object" || Array.isArray(meta)) return;
  for (const key of ACTION_META_KEYS) {
    if (!Object.prototype.hasOwnProperty.call(meta, key)) continue;
    if (!isEmptyMetaValue(meta[key])) {
      delete meta[key];
      out.blocked_action++;
      out.violations.push("meta:" + key);
    }
  }
  if (meta.custom && typeof meta.custom === "object") {
    cleanCustomNode(meta.custom, [], out);
  }
  for (const field of ["title", "author"]) {
    const v = meta[field];
    if (typeof v !== "string") continue;
    let changed = false;
    let t = v.replace(/[\x00-\x1f\x7f]/g, () => {
      changed = true;
      return "";
    });
    t = t.replace(META_TEXT_MARK_RE, () => {
      changed = true;
      return "";
    });
    if (changed) {
      meta[field] = t;
      out.blocked_action++;
      out.violations.push("meta:" + field + ":sanitized");
    }
  }
}

/* ===================== clean: CSS styles ===================== */

function cleanCss(css, idx, out) {
  // 1. strip all CSS comments
  let s = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // 2. @import rules (url(...) and quoted forms)
  s = s.replace(
    /@import\s+(?:url\(\s*(["']?)([^"')]*)\1\s*\)|(["'])([^"']*)\3)[^;]*;?/gi,
    (m, _q1, u1, _q2, u2) => {
      const url = String(u1 || u2 || "").trim();
      if (!isSafeResourceUrl(url)) {
        out.blocked_ssrf++;
        out.violations.push("style[" + idx + "]:ssrf");
        return "";
      }
      return m;
    },
  );
  // 3. url(...) references
  s = s.replace(/url\(\s*(["']?)([^"')]*)\1\s*\)/gi, (m, _q, u) => {
    const url = String(u || "").trim();
    if (!isSafeResourceUrl(url)) {
      out.blocked_ssrf++;
      out.violations.push("style[" + idx + "]:ssrf");
      return "none";
    }
    return m;
  });
  // 4. dangerous execution declarations
  s = s.replace(/[^{};]*?(?:expression\(|-moz-binding|behavior\s*:)[^{};]*;?/gi, () => {
    out.blocked_xss++;
    out.violations.push("style[" + idx + "]:css_exec");
    return "";
  });
  return s;
}

/* ===================== clean: HTML (single-pass linear scan) ===================== */

const CONTAINER_TAGS = new Set([
  "script", "iframe", "object", "embed", "svg", "math", "noscript",
  "template", "textarea", "form", "applet",
]);
const VOID_CONTAINER_TAGS = new Set(["base", "meta"]);
const RES_TAGS = new Set(["link", "img", "source", "audio", "video"]);

function findTagEnd(s, start) {
  // start = index of "<"; returns index of matching ">" (quote aware) or -1
  let q = null;
  for (let i = start + 1; i < s.length; i++) {
    const c = s[i];
    if (q) {
      if (c === q) q = null;
    } else if (c === "\"" || c === "'") {
      q = c;
    } else if (c === ">") {
      return i;
    }
  }
  return -1;
}

function findCommentEnd(s, from) {
  const a = s.indexOf("-->", from);
  const b = s.indexOf("--!>", from);
  if (a === -1 && b === -1) return -1;
  if (a === -1) return b + 4;
  if (b === -1) return a + 3;
  return Math.min(a + 3, b + 4);
}

function isNameBoundary(ch) {
  return ch === undefined || ch === ">" || ch === "/" || /\s/.test(ch);
}

function findContainerEnd(lower, from, tag) {
  // depth-counted scan for the matching close of <tag>; returns index just
  // after the final ">" of the matching </tag>, or -1 if unclosed.
  let depth = 1;
  let i = from;
  const open = "<" + tag;
  const close = "</" + tag;
  while (i < lower.length) {
    const lt = lower.indexOf("<", i);
    if (lt === -1) return -1;
    if (lower.startsWith(close, lt) && isNameBoundary(lower[lt + close.length])) {
      const gt = findTagEnd(lower, lt);
      if (gt === -1) return -1;
      depth--;
      if (depth === 0) return gt + 1;
      i = gt + 1;
      continue;
    }
    if (lower.startsWith(open, lt) && isNameBoundary(lower[lt + open.length])) {
      const gt = findTagEnd(lower, lt);
      if (gt === -1) return -1;
      let j = gt - 1;
      while (j > lt && /\s/.test(lower[j])) j--;
      if (lower[j] !== "/") depth++;
      i = gt + 1;
      continue;
    }
    i = lt + 1;
  }
  return -1;
}

function getAttr(tag, name) {
  const re = new RegExp("(?:^|[\\s/])" + name + "\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)'|([^\\s>]+))", "i");
  const m = re.exec(tag);
  if (!m) return null;
  if (m[1] !== undefined) return m[1];
  if (m[2] !== undefined) return m[2];
  return m[3];
}

const ON_ATTR_RE = /[\s/"']on[a-z0-9_-]+\s*=/i;
const DANGER_PROTO_RE = /(?:javascript:|vbscript:|data:|file:|\/\/)/i;
const DANGER_SCHEME_RE = /^(?:javascript|vbscript|data):/i;

function cleanHtml(html, out) {
  const lower = html.toLowerCase();
  const n = html.length;
  let res = "";
  let i = 0;
  while (i < n) {
    const lt = lower.indexOf("<", i);
    if (lt === -1) {
      res += html.slice(i);
      break;
    }
    res += html.slice(i, lt);
    const c1 = lower[lt + 1];
    if (c1 === "!") {
      if (lower.startsWith("<!--", lt)) {
        const end = findCommentEnd(lower, lt + 4);
        out.blocked_xss++;
        i = end === -1 ? n : end;
        continue;
      }
      // doctype / other <!...> declarations are kept
      const gt = findTagEnd(lower, lt);
      if (gt === -1) {
        res += html.slice(lt);
        break;
      }
      res += html.slice(lt, gt + 1);
      i = gt + 1;
      continue;
    }
    if (c1 === "?") {
      const end = lower.indexOf("?>", lt + 2);
      out.blocked_xss++;
      i = end === -1 ? n : end + 2;
      continue;
    }
    if (c1 === "/") {
      const gt = findTagEnd(lower, lt);
      if (gt === -1) {
        res += html.slice(lt);
        break;
      }
      res += html.slice(lt, gt + 1);
      i = gt + 1;
      continue;
    }
    if (c1 !== undefined && /[a-z]/.test(c1)) {
      const gt = findTagEnd(lower, lt);
      if (gt === -1) {
        res += html.slice(lt);
        break;
      }
      const rawTag = html.slice(lt, gt + 1);
      const nameMatch = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(rawTag);
      const tag = nameMatch[1].toLowerCase();
      if (VOID_CONTAINER_TAGS.has(tag)) {
        out.blocked_xss++;
        i = gt + 1;
        continue;
      }
      if (CONTAINER_TAGS.has(tag)) {
        out.blocked_xss++;
        let j = gt - 1;
        while (j > lt && /\s/.test(lower[j])) j--;
        if (lower[j] === "/") {
          i = gt + 1;
          continue;
        }
        const end = findContainerEnd(lower, gt + 1, tag);
        i = end === -1 ? n : end;
        continue;
      }
      if (RES_TAGS.has(tag)) {
        let verdict = null;
        for (const attr of ["href", "src"]) {
          const v = getAttr(rawTag, attr);
          if (v === null) continue;
          const dv = stripWsCtrl(decodeEntitiesMulti(v));
          if (DANGER_SCHEME_RE.test(dv)) {
            verdict = "xss";
            break;
          }
          if (!isSafeResourceUrl(dv)) {
            verdict = "ssrf";
            break;
          }
        }
        if (verdict === "xss") {
          out.blocked_xss++;
          i = gt + 1;
          continue;
        }
        if (verdict === "ssrf") {
          out.blocked_ssrf++;
          out.violations.push("html:ssrf_tag");
          i = gt + 1;
          continue;
        }
        res += rawTag;
        i = gt + 1;
        continue;
      }
      // all other tags: event handlers / dangerous protocols
      const decoded = decodeEntitiesMulti(rawTag);
      const stripped = stripWsCtrl(decoded);
      if (ON_ATTR_RE.test(decoded) || DANGER_PROTO_RE.test(stripped)) {
        out.blocked_xss++;
        i = gt + 1;
        continue;
      }
      res += rawTag;
      i = gt + 1;
      continue;
    }
    // lone "<" text
    res += "<";
    i = lt + 1;
  }
  return res;
}

/* ===================== clean: entry ===================== */

function cleanTemplate(raw) {
  const tpl = JSON.parse(JSON.stringify(raw == null ? {} : raw));
  const out = { blocked_ssrf: 0, blocked_action: 0, blocked_xss: 0, violations: [] };

  cleanMetadata(tpl.metadata, out);

  if (Array.isArray(tpl.assets)) {
    tpl.assets = tpl.assets.filter((a) => {
      const url = a && typeof a === "object" ? a.url : undefined;
      if (!isSafeResourceUrl(url)) {
        out.blocked_ssrf++;
        out.violations.push("asset:" + (a && a.id !== undefined && a.id !== null ? String(a.id) : "unknown"));
        return false;
      }
      return true;
    });
  }

  if (Array.isArray(tpl.styles)) {
    tpl.styles = tpl.styles.map((css, i) => (typeof css === "string" ? cleanCss(css, i, out) : css));
  }

  if (typeof tpl.html === "string") {
    tpl.html = cleanHtml(tpl.html, out);
  }

  return {
    ok: true,
    template: tpl,
    pdf_violations: [...new Set(out.violations)].sort(),
    blocked_ssrf: out.blocked_ssrf,
    blocked_action: out.blocked_action,
    blocked_xss: out.blocked_xss,
  };
}

/* ===================== audit: helpers ===================== */

function walkFiles(dir, exts) {
  const out = [];
  const stack = [dir];
  while (stack.length) {
    const d = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) stack.push(p);
      else if (e.isFile() && exts.has(path.extname(e.name).toLowerCase())) out.push(p);
    }
  }
  return out.sort();
}

function posixRel(from, to) {
  return path.relative(from, to).split(path.sep).join("/");
}

function cmpStr(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

/* ===================== audit: import cycles ===================== */

const CYCLE_SEP = String.fromCharCode(1);

function findImportCycles(templates, partials) {
  const adj = new Map();
  const nodes = new Set();
  const addEdge = (a, b) => {
    nodes.add(a);
    nodes.add(b);
    let s = adj.get(a);
    if (!s) {
      s = new Set();
      adj.set(a, s);
    }
    s.add(b);
  };
  for (const [id, t] of Object.entries(templates)) {
    nodes.add(id);
    const deps = t && Array.isArray(t.partials) ? t.partials : [];
    for (const d of deps) if (typeof d === "string") addEdge(id, d);
  }
  for (const [id, p] of Object.entries(partials)) {
    nodes.add(id);
    const deps = p && Array.isArray(p.imports) ? p.imports : [];
    for (const d of deps) if (typeof d === "string") addEdge(id, d);
  }
  const ordered = [...nodes].sort();
  const index = new Map(ordered.map((nName, i) => [nName, i]));
  const found = new Set();
  for (let si = 0; si < ordered.length; si++) {
    const start = ordered[si];
    const stack = [start];
    const onPath = new Set([start]);
    const dfs = (u) => {
      const targets = adj.get(u);
      if (!targets) return;
      for (const v of targets) {
        if (index.get(v) < si) continue;
        if (v === start) {
          found.add([...stack, start].join(CYCLE_SEP));
        } else if (!onPath.has(v)) {
          onPath.add(v);
          stack.push(v);
          dfs(v);
          stack.pop();
          onPath.delete(v);
        }
      }
    };
    dfs(start);
  }
  return [...found]
    .map((c) => c.split(CYCLE_SEP))
    .sort((a, b) => {
      const n = Math.min(a.length, b.length);
      for (let i = 0; i < n; i++) {
        const c = cmpStr(a[i], b[i]);
        if (c !== 0) return c;
      }
      return a.length - b.length;
    });
}

/* ===================== audit: sourcemap aware secret tracing ===================== */

const SECRET_PATTERNS = [
  ["aws_key", /\b(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA|A3T[A-Z0-9])[0-9A-Z]{16}\b/g],
  ["github_token", /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b/g],
  ["stripe_key", /\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b/g],
  ["private_key", /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----/g],
];

const B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_INDEX = new Map([...B64_ALPHABET].map((c, i) => [c, i]));

function parseVlqSegment(str) {
  const vals = [];
  let pos = 0;
  while (pos < str.length) {
    let result = 0;
    let shift = 0;
    let cont = true;
    while (cont) {
      if (pos >= str.length) return null;
      const digit = B64_INDEX.get(str[pos++]);
      if (digit === undefined) return null;
      cont = (digit & 32) !== 0;
      result += (digit & 31) << shift;
      shift += 5;
    }
    const neg = (result & 1) !== 0;
    vals.push(neg ? -(result >> 1) : result >> 1);
  }
  return vals;
}

function parseMappings(map) {
  const lines = String(map.mappings || "").split(";");
  const out = new Array(lines.length);
  let src = 0;
  let oLine = 0;
  let oCol = 0;
  for (let li = 0; li < lines.length; li++) {
    const segs = [];
    let gCol = 0;
    const line = lines[li];
    if (line) {
      for (const segStr of line.split(",")) {
        if (!segStr) continue;
        const vals = parseVlqSegment(segStr);
        if (!vals || vals.length === 0) continue;
        gCol += vals[0];
        if (vals.length >= 4) {
          src += vals[1];
          oLine += vals[2];
          oCol += vals[3];
          segs.push([gCol, src, oLine, oCol]);
        } else {
          segs.push([gCol, -1, -1, -1]);
        }
      }
    }
    out[li] = segs;
  }
  return out;
}

function joinSource(root, src) {
  if (!root) return src;
  const s = src == null ? "" : String(src);
  if (root.endsWith("/")) return s.startsWith("/") ? root + s.slice(1) : root + s;
  return s.startsWith("/") ? root + s : root + "/" + s;
}

function makeResolver(map) {
  if (map && Array.isArray(map.sections)) {
    const sections = map.sections
      .filter((s) => s && s.map)
      .map((s) => ({
        line: (s.offset && s.offset.line) | 0,
        col: (s.offset && s.offset.column) | 0,
        resolver: makeResolver(s.map),
      }));
    sections.sort((a, b) => a.line - b.line || a.col - b.col);
    return (gl, gc) => {
      let chosen = null;
      for (const s of sections) {
        if (s.line < gl || (s.line === gl && s.col <= gc)) chosen = s;
        else break;
      }
      if (!chosen) return null;
      const relLine = gl - chosen.line;
      const relCol = relLine === 0 ? gc - chosen.col : gc;
      return chosen.resolver(relLine, relCol);
    };
  }
  const parsed = parseMappings(map || {});
  const sources = Array.isArray(map && map.sources) ? map.sources : [];
  const root = map && typeof map.sourceRoot === "string" ? map.sourceRoot : "";
  return (gl, gc) => {
    const segs = gl >= 0 && gl < parsed.length ? parsed[gl] : null;
    if (!segs || segs.length === 0) return null;
    let best = null;
    for (const s of segs) {
      if (s[0] <= gc) {
        if (s[1] >= 0) best = s;
      } else break;
    }
    if (!best) {
      for (const s of segs) {
        if (s[1] >= 0) {
          best = s;
          break;
        }
      }
    }
    if (!best) return null;
    return { source: joinSource(root, sources[best[1]]), line: best[2] };
  };
}

function lastSourceMapUrl(content) {
  const re = /\/\/[#@]\s*sourceMappingURL\s*=\s*(\S+)/g;
  let m;
  let url = null;
  while ((m = re.exec(content))) url = m[1];
  return url;
}

function loadSourceMap(url, baseDir) {
  try {
    if (url.startsWith("data:")) {
      const m = /^data:application\/json(?:;charset=[^;,]+)?;base64,([\s\S]*)$/.exec(url);
      if (!m) return null;
      return JSON.parse(Buffer.from(m[1].replace(/\s+/g, ""), "base64").toString("utf8"));
    }
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)) return null;
    const clean = url.split(/[?#]/, 1)[0];
    if (!clean) return null;
    const fp = path.resolve(baseDir, clean);
    if (!fs.existsSync(fp)) return null;
    return JSON.parse(fs.readFileSync(fp, "utf8"));
  } catch {
    return null;
  }
}

function computeLineStarts(s) {
  const starts = [0];
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\n") starts.push(i + 1);
  }
  return starts;
}

function lineColAt(starts, idx) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= idx) lo = mid;
    else hi = mid - 1;
  }
  return { line: lo + 1, col: idx - starts[lo] + 1 };
}

function findSecrets(distDir) {
  const findings = new Map();
  for (const fp of walkFiles(distDir, new Set([".js", ".mjs"]))) {
    let content;
    try {
      content = fs.readFileSync(fp, "utf8");
    } catch {
      continue;
    }
    const mapUrl = lastSourceMapUrl(content);
    if (!mapUrl) continue;
    const map = loadSourceMap(mapUrl, path.dirname(fp));
    if (!map) continue;
    let resolver;
    try {
      resolver = makeResolver(map);
    } catch {
      continue;
    }
    const starts = computeLineStarts(content);
    const rel = posixRel(distDir, fp);
    for (const [kind, re] of SECRET_PATTERNS) {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(content))) {
        const pos = lineColAt(starts, m.index);
        const orig = resolver(pos.line - 1, pos.col - 1);
        const key = rel + "|" + pos.line + "|" + pos.col + "|" + kind;
        if (!findings.has(key)) {
          findings.set(key, {
            kind,
            gen_file: rel,
            gen_line: pos.line,
            gen_col: pos.col,
            orig_source: orig ? orig.source : null,
            orig_line: orig ? orig.line + 1 : null,
          });
        }
        if (m[0].length === 0) re.lastIndex++;
      }
    }
  }
  return [...findings.values()].sort(
    (a, b) =>
      cmpStr(a.gen_file, b.gen_file) ||
      a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col ||
      cmpStr(a.kind, b.kind),
  );
}

/* ===================== audit: entry ===================== */

const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const ASSET_EXTS = new Set([".js", ".mjs", ".css", ".html", ".json", ".woff2"]);

function auditDist(distDir) {
  let manifest = {};
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(distDir, "report-manifest.json"), "utf8"));
  } catch {
    manifest = {};
  }
  const templates = manifest.templates && typeof manifest.templates === "object" ? manifest.templates : {};
  const partials = manifest.partials && typeof manifest.partials === "object" ? manifest.partials : {};
  const rendererEntry =
    manifest.rendererEntry && typeof manifest.rendererEntry === "object" ? manifest.rendererEntry : {};

  // ---- orphan assets ----
  const referenced = new Set();
  if (typeof rendererEntry.file === "string") referenced.add(rendererEntry.file);
  for (const t of Object.values(templates)) {
    if (t && typeof t.file === "string") referenced.add(t.file);
    const fonts = t && Array.isArray(t.fonts) ? t.fonts : [];
    for (const f of fonts) if (typeof f === "string") referenced.add(f);
  }
  for (const p of Object.values(partials)) {
    if (p && typeof p.file === "string") referenced.add(p.file);
  }
  const orphanAssets = [];
  for (const fp of walkFiles(path.join(distDir, "assets"), ASSET_EXTS)) {
    const rel = posixRel(distDir, fp);
    if (!referenced.has(rel)) orphanAssets.push(rel);
  }
  orphanAssets.sort();

  // ---- broken refs ----
  const brokenMap = new Map();
  const addBroken = (entry, ref, reason) => {
    brokenMap.set(entry + "|" + ref + "|" + reason, { entry, ref, reason });
  };
  const checkFileExists = (entry, file) => {
    if (typeof file !== "string") return;
    if (!fs.existsSync(path.join(distDir, file))) addBroken(entry, file, "missing_file");
  };
  checkFileExists("rendererEntry", rendererEntry.file);
  for (const [id, t] of Object.entries(templates)) {
    checkFileExists(id, t && t.file);
    const fonts = t && Array.isArray(t.fonts) ? t.fonts : [];
    for (const f of fonts) checkFileExists(id, f);
  }
  for (const [k, p] of Object.entries(partials)) checkFileExists(k, p && p.file);
  const hasKey = (key) =>
    Object.prototype.hasOwnProperty.call(templates, key) || Object.prototype.hasOwnProperty.call(partials, key);
  for (const [id, t] of Object.entries(templates)) {
    const deps = t && Array.isArray(t.partials) ? t.partials : [];
    for (const dep of deps) if (typeof dep === "string" && !hasKey(dep)) addBroken(id, dep, "missing_key");
  }
  for (const [k, p] of Object.entries(partials)) {
    const deps = p && Array.isArray(p.imports) ? p.imports : [];
    for (const dep of deps) if (typeof dep === "string" && !hasKey(dep)) addBroken(k, dep, "missing_key");
  }
  const brokenRefs = [...brokenMap.values()].sort(
    (a, b) => cmpStr(a.entry, b.entry) || cmpStr(a.ref, b.ref) || cmpStr(a.reason, b.reason),
  );

  // ---- SRI ----
  const sriMap = new Map();
  const addSri = (entry, file, reason) => {
    sriMap.set(entry + "|" + reason + "|" + file, { entry, file, reason });
  };
  const checkSri = (entry, file, integrity, needStrong) => {
    const m = typeof integrity === "string" ? SRI_RE.exec(integrity.trim()) : null;
    if (m && typeof file === "string") {
      const fp = path.join(distDir, file);
      if (fs.existsSync(fp)) {
        const got = crypto.createHash(m[1]).update(fs.readFileSync(fp)).digest("base64");
        if (got !== m[2]) addSri(entry, file, "mismatch");
      }
    }
    if (needStrong && (!m || m[1] === "sha256")) addSri(entry, file, "weak_or_missing_sri");
  };
  checkSri("rendererEntry", rendererEntry.file, rendererEntry.integrity, true);
  for (const [id, t] of Object.entries(templates)) checkSri(id, t && t.file, t && t.integrity, true);
  for (const [k, p] of Object.entries(partials)) {
    checkSri(k, p && p.file, p && p.integrity, !!(p && p.isCritical === true));
  }
  const sriFailures = [...sriMap.values()].sort(
    (a, b) => cmpStr(a.entry, b.entry) || cmpStr(a.reason, b.reason) || cmpStr(a.file, b.file),
  );

  // ---- import cycles ----
  const importCycles = findImportCycles(templates, partials);

  // ---- secret findings ----
  const secretFindings = findSecrets(distDir);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

/* ===================== bench ===================== */

function buildBenchTemplate() {
  const styles = [];
  for (let i = 0; i < 120; i++) {
    styles.push(
      i % 4 === 0
        ? '@import url("http://169.254.169.254/s' + i + '.css"); .c' + i + '{background:url("file:///etc/passwd");width:expression(alert(1));}'
        : '.c' + i + '{color:#333;background:url("/static/bg' + i + '.png");}',
    );
  }
  const assets = [];
  for (let i = 0; i < 150; i++) {
    assets.push({ id: "a" + i, url: i % 5 === 0 ? "https://127.0.0.1/x.png" : "/static/img" + i + ".png", kind: "image" });
  }
  let html = "<div>";
  for (let i = 0; i < 240; i++) {
    html += "<p>Row " + i + "</p>";
    if (i % 8 === 0) html += '<img src="http://10.0.0.1/p.png"><svg><svg onload=x>leak</svg></svg><!-- c --!>';
  }
  html += "</div>";
  return {
    metadata: {
      title: "Monthly Report",
      author: "Ops",
      openAction: "/JavaScript (app.alert(1))",
      custom: { safe: "ok", "/Launch": "cmd" },
    },
    styles,
    html,
    assets,
  };
}

function buildBenchDist(tmp) {
  const assetsDir = path.join(tmp, "assets");
  fs.mkdirSync(assetsDir, { recursive: true });
  const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
  const ren = Buffer.from("export const render=1;\n");
  fs.writeFileSync(path.join(assetsDir, "renderer.js"), ren);
  const partials = {};
  for (let i = 0; i < 40; i++) {
    const b = Buffer.from("<div>p" + i + "</div>");
    const rel = "assets/p" + i + ".html";
    fs.writeFileSync(path.join(tmp, rel), b);
    partials["p" + i] = { file: rel, isCritical: i % 2 === 0, imports: i > 0 ? ["p" + (i - 1)] : [], integrity: sri(b) };
  }
  const templates = {};
  for (let i = 0; i < 30; i++) {
    const b = Buffer.from("<html>t" + i + "</html>");
    const rel = "assets/t" + i + ".html";
    fs.writeFileSync(path.join(tmp, rel), b);
    templates["t" + i] = { file: rel, partials: ["p0"], fonts: [], integrity: sri(b) };
  }
  // minified bundle with inline sourcemap carrying a leaked credential
  const map = { version: 3, sources: ["src/config.ts"], mappings: "AAAA" };
  const b64 = Buffer.from(JSON.stringify(map), "utf8").toString("base64");
  const bundle =
    'const cfg={key:"AKIAIOSFODNN7EXAMPLE"};\n//# sourceMappingURL=data:application/json;base64,' + b64 + "\n";
  fs.writeFileSync(path.join(assetsDir, "bundle.js"), bundle);
  fs.writeFileSync(
    path.join(tmp, "report-manifest.json"),
    JSON.stringify({ rendererEntry: { file: "assets/renderer.js", integrity: sri(ren) }, templates, partials }),
  );
}

function runBench() {
  const t0 = performance.now();
  const sample = buildBenchTemplate();
  for (let r = 0; r < 20; r++) cleanTemplate(sample);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdfshield-bench-"));
  try {
    buildBenchDist(tmp);
    for (let k = 0; k < 8; k++) auditDist(tmp);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const dt = (performance.now() - t0) / 1000;
  const maxRss = process.resourceUsage().maxRSS;
  const rssBytes = process.platform === "darwin" ? maxRss : maxRss * 1024;
  console.log(
    JSON.stringify({
      ok: true,
      elapsed_sec: Number(dt.toFixed(4)),
      peak_rss_mib: Number((rssBytes / 1048576).toFixed(1)),
    }),
  );
}

/* ===================== CLI ===================== */

const [, , cmd, arg] = process.argv;
if (cmd === "clean") {
  console.log(JSON.stringify(cleanTemplate(JSON.parse(fs.readFileSync(arg, "utf8")))));
} else if (cmd === "audit") {
  console.log(JSON.stringify(auditDist(arg)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node pdfshield.mjs <clean|audit|bench> [path]");
  process.exit(2);
}
